from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from refund_agent import seed_data
from refund_agent.app import seed as app_seed
from refund_agent.app.models import Customer, Order, OrderItem
from refund_agent.payments import seed as payments_seed
from refund_agent.payments.models import Charge

NOW = datetime(2026, 1, 31, 12, tzinfo=UTC)


def test_app_seed_loads_every_row_and_is_safe_to_repeat(app_conn):
    app_seed.load(app_conn, NOW)
    app_seed.load(app_conn, NOW + timedelta(days=1))

    count = lambda model: app_conn.scalar(select(func.count()).select_from(model))
    assert count(Customer) == len(seed_data.CUSTOMERS)
    assert count(Order) == len(seed_data.ORDERS)
    assert count(OrderItem) == sum(len(order["items"]) for order in seed_data.ORDERS)
    # Order 1001 keeps its first delivery date: a restart must not move the return window.
    assert app_conn.scalar(select(Order.delivered_at).where(Order.id == 1001)) == NOW - timedelta(days=5)


def test_order_total_is_items_plus_shipping(app_conn):
    app_seed.load(app_conn, NOW)
    for order in app_conn.execute(select(Order.id, Order.paid_cents, Order.shipping_cents)):
        items = app_conn.scalar(select(func.sum(OrderItem.price_cents)).where(OrderItem.order_id == order.id))
        assert order.paid_cents == items + order.shipping_cents


def test_payments_charges_match_app_orders(app_conn, payments_conn):
    app_seed.load(app_conn, NOW)
    payments_seed.load(payments_conn, NOW)
    payments_seed.load(payments_conn, NOW)

    orders = app_conn.execute(select(Order.id, Order.paid_cents).order_by(Order.id)).all()
    charges = payments_conn.execute(select(Charge.order_id, Charge.paid_cents).order_by(Charge.order_id)).all()
    assert charges == orders


def test_seed_emails_are_fictional():
    assert all(customer["email"].endswith("@example.com") for customer in seed_data.CUSTOMERS)
