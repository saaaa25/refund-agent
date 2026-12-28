from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    MetaData,
    Numeric,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from refund_agent.db import NAMING


class Base(DeclarativeBase):
    metadata = MetaData(schema="app", naming_convention=NAMING)
    type_annotation_map = {
        int: BigInteger,
        str: Text,
        datetime: DateTime(timezone=True),
        list[int]: ARRAY(BigInteger),
        list[str]: ARRAY(Text),
        dict[str, Any]: JSONB,
    }


def generated_id():
    return mapped_column(Identity(), primary_key=True)


def store_id():
    """Mock store rows come from seed data, which always supplies the id."""
    return mapped_column(primary_key=True, autoincrement=False)


def now_column():
    return mapped_column(server_default=func.now())


# --- Mock store ---


class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[int] = store_id()
    name: Mapped[str]
    email: Mapped[str] = mapped_column(unique=True)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("shipping_cents >= 0 AND paid_cents >= shipping_cents", name="amounts"),
        CheckConstraint("status IN ('processing', 'shipped', 'delivered')", name="status"),
        CheckConstraint("(status = 'delivered') = (delivered_at IS NOT NULL)", name="delivered_at"),
    )
    id: Mapped[int] = store_id()
    customer_id: Mapped[int] = mapped_column(ForeignKey("app.customers.id"), index=True)
    paid_cents: Mapped[int]  # Items plus shipping.
    shipping_cents: Mapped[int]
    delivered_at: Mapped[datetime | None]
    status: Mapped[str]


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (CheckConstraint("price_cents > 0", name="price"),)
    id: Mapped[int] = store_id()
    order_id: Mapped[int] = mapped_column(ForeignKey("app.orders.id"), index=True)
    name: Mapped[str]
    price_cents: Mapped[int]
    final_sale: Mapped[bool]


# --- Agent ---


class Ticket(Base):
    __tablename__ = "tickets"
    __table_args__ = (
        CheckConstraint(
            "status IN ('processing', 'waiting_customer', 'waiting_review', 'refunded', 'refused')",
            name="status",
        ),
    )
    id: Mapped[int] = generated_id()
    customer_id: Mapped[int] = mapped_column(ForeignKey("app.customers.id"), index=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("app.orders.id"))
    status: Mapped[str]
    created_at: Mapped[datetime] = now_column()
    updated_at: Mapped[datetime] = now_column()


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (CheckConstraint("role IN ('customer', 'agent')", name="role"),)
    id: Mapped[int] = generated_id()
    ticket_id: Mapped[int] = mapped_column(ForeignKey("app.tickets.id"), index=True)
    # Set on the agent's replies: at most one per job.
    job_id: Mapped[int | None] = mapped_column(ForeignKey("app.jobs.id"), unique=True)
    role: Mapped[str]
    content: Mapped[str]
    created_at: Mapped[datetime] = now_column()


class Decision(Base):
    __tablename__ = "decisions"
    __table_args__ = (
        # An escalation may carry a proposed amount for the reviewer. A CHECK passes on
        # NULL, so the refund branch tests for it explicitly.
        CheckConstraint(
            "CASE outcome"
            " WHEN 'refund' THEN amount_cents IS NOT NULL AND amount_cents > 0"
            " WHEN 'escalate' THEN amount_cents IS NULL OR amount_cents > 0"
            " ELSE amount_cents IS NULL END",
            name="amount",
        ),
        CheckConstraint("outcome IN ('refund', 'refuse', 'ask_customer', 'escalate')", name="outcome"),
        CheckConstraint("outcome <> 'refund' OR cardinality(item_ids) > 0", name="items"),
    )
    id: Mapped[int] = generated_id()
    ticket_id: Mapped[int] = mapped_column(ForeignKey("app.tickets.id"), index=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("app.jobs.id"), unique=True)
    outcome: Mapped[str]
    amount_cents: Mapped[int | None]
    item_ids: Mapped[list[int]]
    policy_refs: Mapped[list[str]]
    reason: Mapped[str]
    created_at: Mapped[datetime] = now_column()


class Approval(Base):
    __tablename__ = "approvals"
    __table_args__ = (CheckConstraint("verdict IN ('approved', 'rejected')", name="verdict"),)
    id: Mapped[int] = generated_id()
    decision_id: Mapped[int] = mapped_column(ForeignKey("app.decisions.id"), unique=True)
    reviewer: Mapped[str]
    verdict: Mapped[str]
    note: Mapped[str | None]
    created_at: Mapped[datetime] = now_column()


class RefundIntent(Base):
    __tablename__ = "refund_intents"
    __table_args__ = (
        CheckConstraint("amount_cents > 0", name="amount"),
        CheckConstraint("cardinality(item_ids) > 0", name="items"),
        CheckConstraint("status IN ('pending', 'succeeded', 'failed')", name="status"),
        CheckConstraint("(status = 'succeeded') = (payment_ref IS NOT NULL)", name="payment_ref"),
    )
    id: Mapped[int] = generated_id()
    ticket_id: Mapped[int] = mapped_column(ForeignKey("app.tickets.id"), index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("app.orders.id"), index=True)
    item_ids: Mapped[list[int]]
    amount_cents: Mapped[int]
    idempotency_key: Mapped[str] = mapped_column(unique=True)
    status: Mapped[str]
    payment_ref: Mapped[str | None]
    created_at: Mapped[datetime] = now_column()


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint("status IN ('queued', 'running', 'done', 'failed')", name="status"),
        Index("ix_jobs_status_run_after", "status", "run_after"),
        Index("uq_jobs_running_ticket", "ticket_id", unique=True, postgresql_where="status = 'running'"),
    )
    id: Mapped[int] = generated_id()
    ticket_id: Mapped[int] = mapped_column(ForeignKey("app.tickets.id"), index=True)
    status: Mapped[str]
    attempts: Mapped[int] = mapped_column(server_default="0")
    lease_owner: Mapped[str | None]
    lease_until: Mapped[datetime | None]
    run_after: Mapped[datetime] = now_column()


class Event(Base):
    """Append-only: a trigger in the migration rejects UPDATE and DELETE."""

    __tablename__ = "events"
    id: Mapped[int] = generated_id()
    ticket_id: Mapped[int] = mapped_column(ForeignKey("app.tickets.id"), index=True)
    type: Mapped[str]
    payload: Mapped[dict[str, Any]]
    created_at: Mapped[datetime] = now_column()


class ModelCall(Base):
    __tablename__ = "model_calls"
    id: Mapped[int] = generated_id()
    ticket_id: Mapped[int] = mapped_column(ForeignKey("app.tickets.id"), index=True)
    node: Mapped[str]
    model: Mapped[str]
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    latency_ms: Mapped[int]
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
