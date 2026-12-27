import os

from sqlalchemy import Connection, create_engine
from sqlalchemy.dialects.postgresql import insert

from refund_agent.payments.models import Charge
from refund_agent.seed_data import ORDERS, paid_cents


def load(conn: Connection) -> None:
    """Insert one charge per seeded order. Safe to repeat."""
    rows = [{"order_id": order["id"], "paid_cents": paid_cents(order)} for order in ORDERS]
    conn.execute(insert(Charge).on_conflict_do_nothing(), rows)


if __name__ == "__main__":
    with create_engine(os.environ["DATABASE_URL"]).begin() as conn:
        load(conn)
