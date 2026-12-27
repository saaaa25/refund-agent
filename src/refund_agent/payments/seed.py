import os
from datetime import UTC, datetime, timedelta

from sqlalchemy import Connection, create_engine
from sqlalchemy.dialects.postgresql import insert

from refund_agent.app.idempotency import refund_key
from refund_agent.payments.models import Charge, Refund, RefundedItem
from refund_agent.payments.refunds import RefundRequest
from refund_agent.seed_data import ORDERS, PAST_REFUNDS, paid_cents, refunded_order


def load(conn: Connection, now: datetime) -> None:
    """Insert one charge per seeded order, and the past refunds. Safe to repeat."""
    charges = [{"order_id": order["id"], "paid_cents": paid_cents(order)} for order in ORDERS]

    refunds, refunded_items = [], []
    for refund in PAST_REFUNDS:
        order = refunded_order(refund)
        request = RefundRequest(
            order_id=order["id"],
            item_ids=[item["id"] for item in order["items"]],
            amount_cents=paid_cents(order),
        )
        refunds.append(
            {
                "id": refund["id"],
                "order_id": request.order_id,
                "amount_cents": request.amount_cents,
                "idempotency_key": refund_key(request.order_id, request.item_ids),
                "request_hash": request.hash(),
                "created_at": now - timedelta(days=refund["refunded_days_ago"]),
            }
        )
        refunded_items += [{"order_item_id": id, "refund_id": refund["id"]} for id in request.item_ids]

    for model, rows in [(Charge, charges), (Refund, refunds), (RefundedItem, refunded_items)]:
        conn.execute(insert(model).on_conflict_do_nothing(), rows)


if __name__ == "__main__":
    with create_engine(os.environ["DATABASE_URL"]).begin() as conn:
        load(conn, datetime.now(UTC))
