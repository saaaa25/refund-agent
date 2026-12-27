import os
from datetime import UTC, datetime, timedelta

from sqlalchemy import Connection, create_engine
from sqlalchemy.dialects.postgresql import insert

from refund_agent.app.idempotency import refund_key
from refund_agent.app.models import Customer, Decision, Order, OrderItem, RefundIntent, Ticket
from refund_agent.seed_data import CUSTOMERS, ORDERS, PAST_REFUNDS, paid_cents, refunded_order


def load(conn: Connection, now: datetime) -> None:
    """Insert the mock store and its refund history. Existing rows are left alone, so it is safe to repeat."""
    orders, items = [], []
    for order in ORDERS:
        days = order["delivered_days_ago"]
        orders.append(
            {
                "id": order["id"],
                "customer_id": order["customer_id"],
                "paid_cents": paid_cents(order),
                "shipping_cents": order["shipping_cents"],
                "delivered_at": None if days is None else now - timedelta(days=days),
                "status": "shipped" if days is None else "delivered",
            }
        )
        items += [item | {"order_id": order["id"]} for item in order["items"]]

    tickets, decisions, intents = [], [], []
    for refund in PAST_REFUNDS:
        order = refunded_order(refund)
        item_ids = [item["id"] for item in order["items"]]
        when = now - timedelta(days=refund["refunded_days_ago"])
        ids = {"id": refund["id"], "order_id": order["id"], "created_at": when}
        paid = {"amount_cents": paid_cents(order), "item_ids": item_ids}
        tickets.append(ids | {"customer_id": order["customer_id"], "status": "refunded", "updated_at": when})
        decisions.append(
            {"id": refund["id"], "ticket_id": refund["id"], "created_at": when, "outcome": "refund"}
            | {"policy_refs": ["2.1"], "reason": "Within policy."}
            | paid
        )
        intents.append(
            ids
            | paid
            | {"ticket_id": refund["id"], "idempotency_key": refund_key(order["id"], item_ids)}
            | {"status": "succeeded", "payment_ref": str(refund["id"])}
        )

    for model, rows in [
        (Customer, CUSTOMERS),
        (Order, orders),
        (OrderItem, items),
        (Ticket, tickets),
        (Decision, decisions),
        (RefundIntent, intents),
    ]:
        conn.execute(insert(model).on_conflict_do_nothing(), rows)


if __name__ == "__main__":
    with create_engine(os.environ["DATABASE_URL"]).begin() as conn:
        load(conn, datetime.now(UTC))
