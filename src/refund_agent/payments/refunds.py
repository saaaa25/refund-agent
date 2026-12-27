import hashlib
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy import Connection, func, select
from sqlalchemy.dialects.postgresql import insert

from refund_agent.payments.models import Charge, Refund, RefundedItem

# Strict: "600" or 600.0 is a caller bug, not an amount. The limit is PostgreSQL's BIGINT.
PositiveInt = Annotated[int, Field(strict=True, gt=0, lt=2**63)]


def _sorted_unique(item_ids: list[int]) -> list[int]:
    if len(set(item_ids)) != len(item_ids):
        raise ValueError("item_ids must not repeat")
    return sorted(item_ids)


class RefundRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: PositiveInt
    item_ids: Annotated[list[PositiveInt], Field(min_length=1), AfterValidator(_sorted_unique)]
    amount_cents: PositiveInt

    def hash(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class RefundResult(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    order_id: int
    amount_cents: int
    created_at: datetime


class RefundRejected(Exception):
    """Nothing was paid. The caller must roll back its transaction."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def execute_refund(conn: Connection, key: str, request: RefundRequest) -> RefundResult:
    """Pay a refund, or return the original result if this key already paid it.

    Runs inside the caller's transaction, which must roll back on RefundRejected.
    """
    # Refunds of one order run one at a time from here until the transaction ends.
    paid_cents = conn.scalar(
        select(Charge.paid_cents).where(Charge.order_id == request.order_id).with_for_update()
    )

    earlier = conn.execute(select(Refund.__table__).where(Refund.idempotency_key == key)).one_or_none()
    if earlier:
        if earlier.request_hash != request.hash():
            raise RefundRejected("idempotency_key_reused")
        return RefundResult.model_validate(earlier)

    if paid_cents is None:
        raise RefundRejected("unknown_order")

    refund = conn.execute(
        insert(Refund)
        .values(
            order_id=request.order_id,
            amount_cents=request.amount_cents,
            idempotency_key=key,
            request_hash=request.hash(),
        )
        .on_conflict_do_nothing(index_elements=[Refund.idempotency_key])
        .returning(Refund.__table__)
    ).one_or_none()
    if refund is None:
        # The key was committed after the check above. The same request would have waited on
        # the same charge row, so this one must be for a different order.
        raise RefundRejected("idempotency_key_reused")

    newly_refunded = conn.scalars(
        insert(RefundedItem)
        .values([{"order_item_id": item_id, "refund_id": refund.id} for item_id in request.item_ids])
        .on_conflict_do_nothing()
        .returning(RefundedItem.order_item_id)
    ).all()
    if len(newly_refunded) != len(request.item_ids):
        raise RefundRejected("item_already_refunded")

    total_refunded = conn.scalar(
        select(func.sum(Refund.amount_cents)).where(Refund.order_id == request.order_id)
    )
    if total_refunded > paid_cents:
        raise RefundRejected("exceeds_amount_paid")

    return RefundResult.model_validate(refund)
