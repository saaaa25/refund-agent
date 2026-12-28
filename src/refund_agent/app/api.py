import os
import secrets
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import Engine, select, text

from refund_agent.app import metrics, reviews, tickets
from refund_agent.app.models import Event, Message, Order, Ticket
from refund_agent.app.store import orders_with_items
from refund_agent.db import get_engine

app = FastAPI(title="Refund agent")

EngineDep = Annotated[Engine, Depends(get_engine, scope="lifespan")]

# --- Who is calling ---

REVIEWER = "reviewer"


def get_caller(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))],
) -> int | str:
    """A customer id, or REVIEWER. Tokens come from the environment: demo-grade login only."""
    token = credentials.credentials if credentials else ""
    known = {"REVIEWER_TOKEN": REVIEWER} | {f"CUSTOMER_{id}_TOKEN": id for id in range(1, 6)}
    for name, caller in known.items():
        expected = os.environ.get(name)
        if expected and secrets.compare_digest(token.encode(), expected.encode()):
            return caller
    raise HTTPException(401, "invalid token", headers={"WWW-Authenticate": "Bearer"})


CallerDep = Annotated[int | str, Depends(get_caller)]


def get_customer_id(caller: CallerDep) -> int:
    if caller == REVIEWER:
        raise HTTPException(403, "customers only")
    return caller


def require_reviewer(caller: CallerDep) -> None:
    if caller != REVIEWER:
        raise HTTPException(403, "reviewers only")


CustomerDep = Annotated[int, Depends(get_customer_id)]

# --- Shapes ---


class NewMessage(BaseModel):
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class ItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    name: str
    price_cents: int
    final_sale: bool


class OrderOut(BaseModel):
    id: int
    status: str
    delivered_at: datetime | None
    shipping_cents: int
    paid_cents: int
    items: list[ItemOut]


class TicketCreated(BaseModel):
    id: int


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    role: str
    content: str
    created_at: datetime


class TicketOut(BaseModel):
    id: int
    order_id: int | None
    status: str
    messages: list[MessageOut]


class TicketSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    customer_id: int
    order_id: int | None
    status: str
    updated_at: datetime
    message: str


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    type: str
    payload: dict[str, Any]
    created_at: datetime


class PolicySection(BaseModel):
    id: str
    title: str
    text: str


class ReviewOut(BaseModel):
    """`decision_id` is null if the agent failed before it decided. If the outcome is
    "refund", or a verdict is already set, a payment did not go through: approving retries it."""

    ticket_id: int
    order_id: int | None
    waiting_since: datetime
    messages: list[MessageOut]
    decision_id: int | None
    outcome: str | None
    amount_cents: int | None
    items: list[str]
    policy_refs: list[str] | None
    reason: str | None
    verdict: str | None
    allowed: list[Literal["approved", "rejected"]]
    can_retry: bool
    order: OrderOut | None
    policy: list[PolicySection]


class MetricsSummary(BaseModel):
    """Latency is per model call."""

    tickets: dict[str, int]
    refunds: int
    refunded_cents: int
    crashes_recovered: int
    model_calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    median_latency_ms: int | None
    p95_latency_ms: int | None


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verdict: Literal["approved", "rejected"]
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = None


# --- Endpoints ---


@app.get("/health")
def health(engine: EngineDep) -> dict[str, str]:
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.post("/tickets", status_code=201)
def create_ticket(body: NewMessage, customer_id: CustomerDep, engine: EngineDep) -> TicketCreated:
    with engine.begin() as conn:
        return TicketCreated(id=tickets.create_ticket(conn, customer_id, body.message))


@app.post("/tickets/{ticket_id}/messages", status_code=202)
def add_message(ticket_id: int, body: NewMessage, customer_id: CustomerDep, engine: EngineDep) -> None:
    try:
        with engine.begin() as conn:
            tickets.add_customer_message(conn, customer_id, ticket_id, body.message)
    except tickets.TicketNotFound:
        raise HTTPException(404, "ticket not found") from None
    except tickets.NotWaitingForCustomer:
        raise HTTPException(409, "this ticket is not waiting for an answer") from None


@app.get("/tickets")
def list_tickets(caller: CallerDep, engine: EngineDep) -> list[TicketSummary]:
    with engine.connect() as conn:
        return tickets.list_tickets(conn, None if caller == REVIEWER else caller)


@app.get("/orders")
def list_orders(customer_id: CustomerDep, engine: EngineDep) -> list[OrderOut]:
    with engine.connect() as conn:
        return orders_with_items(conn, Order.customer_id == customer_id)


@app.get("/tickets/{ticket_id}")
def get_ticket(ticket_id: int, caller: CallerDep, engine: EngineDep) -> TicketOut:
    with engine.connect() as conn:
        ticket = conn.execute(select(Ticket.__table__).where(Ticket.id == ticket_id)).one_or_none()
        if ticket is None or caller not in (REVIEWER, ticket.customer_id):
            raise HTTPException(404, "ticket not found")
        messages = conn.execute(select(Message.__table__).where(Message.ticket_id == ticket_id).order_by(Message.id))
        return TicketOut(id=ticket.id, order_id=ticket.order_id, status=ticket.status, messages=messages.all())


@app.get("/tickets/{ticket_id}/events", dependencies=[Depends(require_reviewer)])
def get_events(ticket_id: int, engine: EngineDep) -> list[EventOut]:
    with engine.connect() as conn:
        return conn.execute(select(Event.__table__).where(Event.ticket_id == ticket_id).order_by(Event.id)).all()


@app.get("/reviews", dependencies=[Depends(require_reviewer)])
def get_reviews(engine: EngineDep) -> list[ReviewOut]:
    with engine.connect() as conn:
        return reviews.waiting_reviews(conn)


@app.post("/tickets/{ticket_id}/retry", status_code=202, dependencies=[Depends(require_reviewer)])
def retry_ticket(ticket_id: int, engine: EngineDep) -> None:
    try:
        with engine.begin() as conn:
            reviews.retry(conn, ticket_id, REVIEWER)
    except tickets.TicketNotFound:
        raise HTTPException(404, "ticket not found") from None
    except reviews.CannotReview as error:
        raise HTTPException(409, str(error)) from None


@app.get("/metrics/summary", dependencies=[Depends(require_reviewer)])
def get_metrics(engine: EngineDep) -> MetricsSummary:
    with engine.connect() as conn:
        return metrics.summary(conn)


@app.post("/reviews/{decision_id}", dependencies=[Depends(require_reviewer)])
def review(decision_id: int, body: Verdict, engine: EngineDep) -> Verdict:
    try:
        with engine.begin() as conn:
            reviews.record_verdict(conn, decision_id, REVIEWER, body.verdict, body.note)
    except reviews.DecisionNotFound:
        raise HTTPException(404, "decision not found") from None
    except (reviews.AlreadyReviewed, reviews.CannotReview) as error:
        raise HTTPException(409, str(error)) from None
    return body
