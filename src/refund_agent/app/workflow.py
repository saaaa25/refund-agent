"""The refund workflow. Any node may run again after a crash, so every side effect is repeatable:

- each transaction first checks that this worker still holds the job;
- decisions and replies are unique per job, so a repeat finds the first one;
- payments use an idempotency key.
"""

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypedDict

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt
from psycopg.rows import dict_row
from sqlalchemy import Connection, Engine, func, select, update
from sqlalchemy.dialects.postgresql import insert

from refund_agent.app.crash import crash_point
from refund_agent.app.idempotency import refund_key
from refund_agent.app.model import Assessment, Intent, Model, Reply, ask_model, customer_text
from refund_agent.app.models import Decision, Message, RefundIntent, Ticket
from refund_agent.app.payments_client import PaymentRejected, PaymentsClient
from refund_agent.app.queue import ClaimedJob, record_event, require_lease
from refund_agent.app.reviews import verdict_on
from refund_agent.app.rules import Claim, RuleDecision, Rules, decide as apply_rules
from refund_agent.app.store import match_items, order_facts
from refund_agent.app.tickets import set_status
from refund_agent.clock import Clock


class NotApproved(Exception):
    """A refund was about to be paid without the approval it needs."""


@dataclass(frozen=True)
class Context:
    engine: Engine
    model: Model
    find_policy: Callable[[str], list[dict]]
    payments: PaymentsClient
    rules: Rules
    clock: Clock
    job: ClaimedJob

    def ask(self, node, payload, schema, **checks):
        return ask_model(self.engine, self.job, self.model, node, payload, schema, **checks)


class State(TypedDict, total=False):
    job_id: int  # The job that started this round. A verdict continues it under a new job.
    intent: dict | None
    order_id: int | None
    item_ids: list[int]
    policy: list[dict]
    assessment: dict | None
    decision_id: int
    outcome: str  # From the rules: refund, refuse, ask_customer or escalate.
    verdict: str  # From the reviewer: approved or rejected.
    result: str  # From the payment: paid, duplicate or rejected.
    idempotency_key: str
    payment_ref: str


# --- Nodes ---


def intake(state: State, ctx: Context) -> State:
    intent = ctx.ask("intake", {"conversation": _conversation(ctx)}, Intent)
    # A ticket keeps its state between customer replies, so clear what the last round left.
    return {
        "intent": intent and intent.model_dump(),
        "order_id": None,
        "item_ids": [],
        "assessment": None,
        "outcome": "",
        "verdict": "",
        "result": "",
    }


def identify_order(state: State, ctx: Context) -> State:
    intent = state["intent"]
    if not intent or intent["order_id"] is None:
        return {}
    with ctx.engine.begin() as conn:
        require_lease(conn, ctx.job)
        facts = order_facts(conn, _customer_id(conn, ctx), intent["order_id"])
        if facts is None:
            return {}
        conn.execute(update(Ticket).where(Ticket.id == ctx.job.ticket_id).values(order_id=facts.order_id))
    return {"order_id": facts.order_id, "item_ids": match_items(facts, intent["items"], intent["whole_order"])}


def retrieve_policy(state: State, ctx: Context) -> State:
    return {"policy": ctx.find_policy(customer_text(_conversation(ctx)))}


def assess(state: State, ctx: Context) -> State:
    payload = {"conversation": _conversation(ctx), "policy": state["policy"]}
    given = {section["id"] for section in state["policy"]}
    assessment = ctx.ask("assess", payload, Assessment, is_valid=lambda answer: given.issuperset(answer.policy_refs))
    if assessment:
        with ctx.engine.begin() as conn:
            require_lease(conn, ctx.job)
            record_event(conn, ctx.job.ticket_id, "assessment", **assessment.model_dump())
    return {"assessment": assessment and assessment.model_dump()}


def decide(state: State, ctx: Context) -> State:
    with ctx.engine.begin() as conn:
        require_lease(conn, ctx.job)
        ruling = _judge(conn, state, ctx)
        inserted = conn.execute(
            insert(Decision)
            .values(
                job_id=ctx.job.id,
                ticket_id=ctx.job.ticket_id,
                outcome=ruling.outcome,
                amount_cents=ruling.amount_cents,
                item_ids=list(ruling.item_ids),
                policy_refs=list(ruling.policy_refs),
                reason=ruling.reason,
            )
            .on_conflict_do_nothing(index_elements=[Decision.job_id])
            .returning(Decision.id)
        ).one_or_none()
        # After a crash the first decision stands, even if the facts have changed since.
        decision = conn.execute(select(Decision.__table__).where(Decision.job_id == ctx.job.id)).one()
        if inserted:
            record_event(
                conn,
                ctx.job.ticket_id,
                "decision",
                outcome=decision.outcome,
                amount_cents=decision.amount_cents,
                policy_refs=decision.policy_refs,
                reason=decision.reason,
            )
            if decision.outcome == "escalate":
                set_status(conn, ctx.job.ticket_id, "waiting_review")
    return {"decision_id": decision.id, "outcome": decision.outcome}


def ask_customer(state: State, ctx: Context) -> State:
    with ctx.engine.begin() as conn:
        require_lease(conn, ctx.job)
        question = conn.scalar(select(Decision.reason).where(Decision.id == state["decision_id"]))
        _reply_once(conn, ctx, question, "waiting_customer")
    return {}


def await_approval(state: State, ctx: Context) -> State:
    # No side effects here: this node runs again when the workflow resumes.
    return {"verdict": interrupt({"decision_id": state["decision_id"]})}


def execute_refund(state: State, ctx: Context) -> State:
    with ctx.engine.begin() as conn:
        require_lease(conn, ctx.job)
        decision = conn.execute(select(Decision.__table__).where(Decision.id == state["decision_id"])).one()
        _require_permission(conn, decision)
        order_id = conn.scalar(select(Ticket.order_id).where(Ticket.id == decision.ticket_id))
        key = refund_key(order_id, decision.item_ids)
        if not _record_intent(conn, key, order_id, decision):
            record_event(conn, ctx.job.ticket_id, "duplicate_refund", idempotency_key=key)
            return {"result": "duplicate"}

    # The intent is committed. From here on a crash or timeout leaves it "pending", and the
    # next attempt repeats the call with the same key.
    crash_point("before_payment_call")
    try:
        payment_ref = ctx.payments.refund(key, order_id, decision.item_ids, decision.amount_cents)
    except PaymentRejected as rejection:
        return {"result": _record_rejection(ctx, key, rejection.code)}
    crash_point("after_payment_commits")
    return {"result": "paid", "idempotency_key": key, "payment_ref": payment_ref}


def confirm(state: State, ctx: Context) -> State:
    with ctx.engine.begin() as conn:
        require_lease(conn, ctx.job)
        conn.execute(
            update(RefundIntent)
            .where(RefundIntent.idempotency_key == state["idempotency_key"])
            .values(status="succeeded", payment_ref=state["payment_ref"])
        )
        set_status(conn, ctx.job.ticket_id, "refunded")
        crash_point("before_app_commit")
    return {}


def notify(state: State, ctx: Context) -> State:
    with ctx.engine.connect() as conn:
        decision = conn.execute(select(Decision.__table__).where(Decision.id == state["decision_id"])).one()
    paid = state["result"] == "paid"
    amount = f"{decision.amount_cents / 100:.2f}" if paid else None
    if state["result"] == "duplicate":
        reason = "A refund for this was already made or is on its way."
    elif state.get("verdict") == "rejected":
        # Not the decision's reason, which only says why a person had to look at it.
        reason = "We reviewed the request and it does not qualify for a refund."
    else:
        reason = decision.reason
    payload = {"outcome": "refunded" if paid else "refused", "amount_usd": amount, "reason": reason}

    expected = {amount} if paid else set()
    reply = ctx.ask("notify", payload, Reply, is_valid=lambda answer: _amounts_in(answer.text) == expected)
    if reply:
        text = reply.text
    elif paid:
        text = f"We have refunded ${amount} to your original payment method."
    else:
        text = f"We are sorry, but we cannot refund this request. {reason}"

    with ctx.engine.begin() as conn:
        require_lease(conn, ctx.job)
        _reply_once(conn, ctx, text, "refunded" if paid else "refused")
    return {}


# --- Helpers ---


def _customer_id(conn: Connection, ctx: Context) -> int:
    return conn.scalar(select(Ticket.customer_id).where(Ticket.id == ctx.job.ticket_id))


def _conversation(ctx: Context) -> list[dict]:
    with ctx.engine.connect() as conn:
        messages = conn.execute(
            select(Message.role, Message.content).where(Message.ticket_id == ctx.job.ticket_id).order_by(Message.id)
        )
        return [{"from": message.role, "text": message.content} for message in messages]


def _judge(conn: Connection, state: State, ctx: Context) -> RuleDecision:
    if not state["intent"] or not state["assessment"]:
        return RuleDecision("escalate", ("3.5",), "The agent could not interpret the request.")
    # Read the facts again: they may have changed since identify_order.
    facts = state["order_id"] and order_facts(conn, _customer_id(conn, ctx), state["order_id"])
    claim = Claim(
        reason=state["assessment"]["reason"],
        item_ids=tuple(state["item_ids"]),
        confidence=state["assessment"]["confidence"],
        opened=state["intent"]["opened"],
    )
    questions_asked = conn.scalar(
        select(func.count()).where(
            Decision.ticket_id == ctx.job.ticket_id,
            Decision.outcome == "ask_customer",
            Decision.job_id != ctx.job.id,
        )
    )
    return apply_rules(claim, facts, ctx.rules, ctx.clock, questions_asked)


def _reply_once(conn: Connection, ctx: Context, text: str, status: str) -> None:
    """Send one reply per job. A repeat must not touch the status: the customer may have answered."""
    sent = conn.execute(
        insert(Message)
        .values(job_id=ctx.job.id, ticket_id=ctx.job.ticket_id, role="agent", content=text)
        .on_conflict_do_nothing(index_elements=[Message.job_id])
        .returning(Message.id)
    ).one_or_none()
    if sent:
        set_status(conn, ctx.job.ticket_id, status)


def _require_permission(conn: Connection, decision) -> None:
    if decision.outcome == "refund":
        return
    if decision.outcome != "escalate" or decision.amount_cents is None or verdict_on(conn, decision.id) != "approved":
        raise NotApproved(f"decision {decision.id}")


def _record_intent(conn: Connection, key: str, order_id: int, decision) -> bool:
    """Record what is about to be paid. False if another ticket is already refunding the same items."""
    values = {
        "ticket_id": decision.ticket_id,
        "order_id": order_id,
        "item_ids": decision.item_ids,
        "amount_cents": decision.amount_cents,
        "status": "pending",
    }
    conn.execute(insert(RefundIntent).values(idempotency_key=key, **values).on_conflict_do_nothing())
    intent = conn.execute(
        select(RefundIntent.id, RefundIntent.ticket_id, RefundIntent.status)
        .where(RefundIntent.idempotency_key == key)
        .with_for_update()
    ).one()
    if intent.status == "failed":
        # Nothing was paid under this key, so it may be tried again.
        conn.execute(update(RefundIntent).where(RefundIntent.id == intent.id).values(**values))
        return True
    return intent.ticket_id == decision.ticket_id


def _record_rejection(ctx: Context, key: str, code: str) -> str:
    duplicate = code == "item_already_refunded"
    with ctx.engine.begin() as conn:
        require_lease(conn, ctx.job)
        conn.execute(update(RefundIntent).where(RefundIntent.idempotency_key == key).values(status="failed"))
        record_event(conn, ctx.job.ticket_id, "payment_rejected", code=code)
        if not duplicate:
            set_status(conn, ctx.job.ticket_id, "waiting_review")
    return "duplicate" if duplicate else "rejected"


def _amounts_in(text: str) -> set[str]:
    return {amount.replace(",", "") for amount in re.findall(r"\$\s?(\d[\d,]*(?:\.\d+)?)", text)}


# --- Graph ---


def _as_node(function: Callable[[State, Context], State]):
    name = function.__name__

    def node(state: State, runtime: Runtime[Context]) -> State:
        ctx = runtime.context
        changes = function(state, ctx)
        with ctx.engine.begin() as conn:
            require_lease(conn, ctx.job)
            record_event(conn, ctx.job.ticket_id, "node", node=name, job_id=ctx.job.id)
        # The harshest moment: the node has run, but LangGraph has not saved that yet.
        crash_point(f"after_{name}")
        return changes

    return node


def build_graph(checkpointer):
    graph = StateGraph(State, context_schema=Context)
    for function in [
        intake, identify_order, retrieve_policy, assess, decide,
        ask_customer, await_approval, execute_refund, confirm, notify,
    ]:  # fmt: skip
        graph.add_node(function.__name__, _as_node(function))

    graph.add_edge(START, "intake")
    graph.add_edge("intake", "identify_order")
    graph.add_edge("identify_order", "retrieve_policy")
    graph.add_edge("retrieve_policy", "assess")
    graph.add_edge("assess", "decide")
    graph.add_conditional_edges(
        "decide",
        lambda state: state["outcome"],
        {"refund": "execute_refund", "refuse": "notify", "ask_customer": "ask_customer", "escalate": "await_approval"},
    )
    graph.add_conditional_edges(
        "execute_refund", lambda state: state["result"], {"paid": "confirm", "duplicate": "notify", "rejected": END}
    )
    graph.add_edge("confirm", "notify")
    graph.add_edge("notify", END)
    graph.add_edge("ask_customer", END)
    graph.add_conditional_edges(
        "await_approval", lambda state: state["verdict"], {"approved": "execute_refund", "rejected": "notify"}
    )
    return graph.compile(checkpointer=checkpointer)


def run_workflow(graph, ctx: Context) -> None:
    """Start the workflow for a job, continue where a dead worker left it, or resume after a verdict."""
    # One thread per ticket. "sync" saves each step before the next one starts.
    config = {"configurable": {"thread_id": str(ctx.job.ticket_id)}}

    def run(input):
        graph.invoke(input, config, context=ctx, durability="sync")

    saved = graph.get_state(config)
    is_new_job = saved.values.get("job_id") != ctx.job.id
    with ctx.engine.connect() as conn:
        status = conn.scalar(select(Ticket.status).where(Ticket.id == ctx.job.ticket_id))
        decision_id = conn.scalar(select(func.max(Decision.id)).where(Decision.ticket_id == ctx.job.ticket_id))
        verdict = verdict_on(conn, decision_id)

    if is_new_job and not (verdict and saved.next):
        # A new ticket, a customer's answer, or a retry after the payment was rejected: start from
        # the top with fresh facts. Unless an earlier job already finished the ticket.
        if status == "processing":
            run({"job_id": ctx.job.id})
        return
    if saved.next and not saved.interrupts:
        run(None)
        saved = graph.get_state(config)
    if saved.interrupts and verdict:
        # The node that pauses returns this value. The approval itself is checked again before paying.
        run(Command(resume=verdict))


# --- Checkpoints ---


def open_checkpointer(database_url: str) -> PostgresSaver:
    """The tables land in the `app` schema, which is the role's default."""
    conn = psycopg.connect(
        database_url.replace("postgresql+psycopg://", "postgresql://"),
        autocommit=True,
        prepare_threshold=0,
        row_factory=dict_row,
    )
    # The state is plain JSON-like data, so no custom type may be loaded from the database.
    return PostgresSaver(conn, serde=JsonPlusSerializer(allowed_msgpack_modules=None))


def setup_checkpoints(database_url: str) -> None:
    checkpointer = open_checkpointer(database_url)
    checkpointer.setup()
    checkpointer.conn.close()


if __name__ == "__main__":
    setup_checkpoints(os.environ["DATABASE_URL"])
