from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    MetaData,
    Text,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from refund_agent.db import NAMING


class Base(DeclarativeBase):
    metadata = MetaData(schema="payments", naming_convention=NAMING)
    type_annotation_map = {int: BigInteger, str: Text, datetime: DateTime(timezone=True)}


class Charge(Base):
    __tablename__ = "charges"
    __table_args__ = (CheckConstraint("paid_cents >= 0", name="paid"),)
    # The order lives in the app schema, which this service cannot see: no foreign key.
    order_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    paid_cents: Mapped[int]


class Refund(Base):
    __tablename__ = "refunds"
    __table_args__ = (CheckConstraint("amount_cents > 0", name="amount"),)
    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("payments.charges.order_id"), index=True)
    amount_cents: Mapped[int]
    idempotency_key: Mapped[str] = mapped_column(unique=True)
    request_hash: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class RefundedItem(Base):
    __tablename__ = "refunded_items"
    order_item_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    refund_id: Mapped[int] = mapped_column(ForeignKey("payments.refunds.id"), index=True)
