"""What reviewers see and decide."""

from sqlalchemy import Connection, func, select
from sqlalchemy.dialects.postgresql import insert

from refund_agent.app.models import Approval, Decision, Message, Order, OrderItem, Ticket
from refund_agent.app.policy import policy_sections
from refund_agent.app.queue import enqueue, record_event
from refund_agent.app.store import orders_with_items
from refund_agent.app.tickets import TicketNotFound, set_status

# An automatic refund only gets here if its payment did not go through. Approving retries it, but it
# cannot be rejected: the money may already have moved.
ALLOWED = {"escalate": ("approved", "rejected"), "refund": ("approved",)}


def allowed_verdicts(outcome: str | None, amount_cents: int | None, earlier: str | None) -> list[str]:
    """What a reviewer can do with a waiting ticket."""
    if earlier:
        return [earlier]  # Repeating it tries again.
    # Without an amount there is nothing to approve.
    return [verdict for verdict in ALLOWED.get(outcome, ()) if verdict == "rejected" or amount_cents]


class DecisionNotFound(Exception):
    pass


class AlreadyReviewed(Exception):
    """Someone gave the opposite verdict first."""


class CannotReview(Exception):
    pass


def record_verdict(conn: Connection, decision_id: int, reviewer: str, verdict: str, note: str | None) -> None:
    """Save the verdict and queue the ticket. Repeating the same verdict is safe.

    If the ticket is waiting again after an approval, because the payment did not go through,
    repeating the approval tries again.
    """
    ticket = conn.execute(
        select(Ticket.id, Ticket.status)
        .join(Decision, Decision.ticket_id == Ticket.id)
        .where(Decision.id == decision_id)
        # Reviewers acting at the same time take turns here.
        .with_for_update(of=Ticket)
    ).one_or_none()
    if ticket is None:
        raise DecisionNotFound
    decision = conn.execute(select(Decision.__table__).where(Decision.id == decision_id)).one()
    is_latest = decision_id == conn.scalar(select(func.max(Decision.id)).where(Decision.ticket_id == ticket.id))

    earlier = verdict_on(conn, decision_id)
    if earlier is None:
        if not is_latest or ticket.status != "waiting_review":
            raise CannotReview("this decision is not waiting for a review")
        if verdict not in allowed_verdicts(decision.outcome, decision.amount_cents, earlier):
            raise CannotReview(f"this request cannot be {verdict}")
        conn.execute(insert(Approval).values(decision_id=decision_id, reviewer=reviewer, verdict=verdict, note=note))
        record_event(conn, ticket.id, "review", decision_id=decision_id, reviewer=reviewer, verdict=verdict, note=note)
    elif earlier != verdict:
        raise AlreadyReviewed(f"this decision was already {earlier}")

    if is_latest and ticket.status == "waiting_review":
        set_status(conn, ticket.id, "processing")
        enqueue(conn, ticket.id)


def retry(conn: Connection, ticket_id: int, reviewer: str) -> None:
    """Start a ticket again that failed, for example during a model outage.

    Only if there is nothing to approve or reject, so this never replaces a review.
    """
    ticket = conn.execute(select(Ticket.__table__).where(Ticket.id == ticket_id).with_for_update()).one_or_none()
    if ticket is None:
        raise TicketNotFound
    if not any(item["ticket_id"] == ticket_id and item["can_retry"] for item in waiting_reviews(conn)):
        raise CannotReview("this request did not fail, so it cannot be tried again")
    record_event(conn, ticket_id, "retry", reviewer=reviewer)
    set_status(conn, ticket_id, "processing")
    enqueue(conn, ticket_id)


def verdict_on(conn: Connection, decision_id: int) -> str | None:
    return conn.scalar(select(Approval.verdict).where(Approval.decision_id == decision_id))


def waiting_reviews(conn: Connection) -> list[dict]:
    """Every ticket that waits for a reviewer, oldest first.

    One whose job kept failing may have no decision to approve. It is listed all the same.
    """
    latest = (
        select(Decision.__table__)
        .where(Decision.ticket_id == Ticket.id)
        .order_by(Decision.id.desc())
        .limit(1)
        .lateral("latest")
    )
    waiting = conn.execute(
        select(
            Ticket.id.label("ticket_id"),
            Ticket.order_id,
            Ticket.updated_at.label("waiting_since"),
            latest.c.id.label("decision_id"),
            latest.c.outcome,
            latest.c.amount_cents,
            latest.c.item_ids,
            latest.c.policy_refs,
            latest.c.reason,
            Approval.verdict,
        )
        .outerjoin(latest, latest.c.ticket_id == Ticket.id)
        .outerjoin(Approval, Approval.decision_id == latest.c.id)
        .where(Ticket.status == "waiting_review")
        .order_by(Ticket.updated_at, Ticket.id)
    ).all()
    reviews = []
    for row in waiting:
        allowed = allowed_verdicts(row.outcome, row.amount_cents, row.verdict)
        details = {
            "items": conn.scalars(
                select(OrderItem.name).where(OrderItem.id.in_(row.item_ids or [])).order_by(OrderItem.id)
            ).all(),
            "order": next(iter(orders_with_items(conn, Order.id == row.order_id)), None),
            "policy": [section for section in policy_sections() if section["id"] in (row.policy_refs or [])],
            "allowed": allowed,
            "can_retry": not allowed,  # The agent failed. Its latest decision, if any, is not up for review.
            "messages": conn.execute(
                select(Message.__table__).where(Message.ticket_id == row.ticket_id).order_by(Message.id)
            ).all(),
        }
        reviews.append(row._asdict() | details)
    return reviews
