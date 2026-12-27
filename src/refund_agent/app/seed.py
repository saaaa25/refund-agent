import os
from datetime import UTC, datetime, timedelta

from sqlalchemy import Connection, create_engine
from sqlalchemy.dialects.postgresql import insert

from refund_agent.app.models import Customer, Order, OrderItem
from refund_agent.seed_data import CUSTOMERS, ORDERS, paid_cents


def load(conn: Connection, now: datetime) -> None:
    """Insert the mock store. Existing rows are left alone, so it is safe to repeat."""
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

    for model, rows in [(Customer, CUSTOMERS), (Order, orders), (OrderItem, items)]:
        conn.execute(insert(model).on_conflict_do_nothing(), rows)


if __name__ == "__main__":
    with create_engine(os.environ["DATABASE_URL"]).begin() as conn:
        load(conn, datetime.now(UTC))
