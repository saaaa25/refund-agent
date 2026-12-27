"""Guarantees the payments database enforces on its own."""

import pytest
from alembic import command
from sqlalchemy import insert, text
from sqlalchemy.exc import IntegrityError, ProgrammingError

from conftest import alembic_config
from refund_agent.payments.models import Charge, Refund, RefundedItem


def refund(**values):
    row = {"order_id": 1, "amount_cents": 500, "idempotency_key": "k", "request_hash": "h"}
    return insert(Refund).values(row | values).returning(Refund.id)


@pytest.fixture
def charge(payments_conn):
    payments_conn.execute(insert(Charge).values(order_id=1, paid_cents=1000))


def test_migrations_match_models(payments_engine, payments_url):
    command.check(alembic_config("payments", payments_url))


def test_invariant_1_one_refund_per_idempotency_key(payments_conn, charge):
    payments_conn.execute(refund())
    with pytest.raises(IntegrityError, match="uq_refunds_idempotency_key"):
        payments_conn.execute(refund())


def test_invariant_1_item_is_refunded_once_even_under_another_key(payments_conn, charge):
    first = payments_conn.scalar(refund(idempotency_key="a"))
    second = payments_conn.scalar(refund(idempotency_key="b"))
    payments_conn.execute(insert(RefundedItem).values(order_item_id=1, refund_id=first))
    with pytest.raises(IntegrityError, match="pk_refunded_items"):
        payments_conn.execute(insert(RefundedItem).values(order_item_id=1, refund_id=second))


def test_refund_needs_a_charge(payments_conn):
    with pytest.raises(IntegrityError, match="fk_refunds_order_id"):
        payments_conn.execute(refund())


@pytest.mark.parametrize("amount", [0, -1])
def test_refund_amount_is_positive(payments_conn, charge, amount):
    with pytest.raises(IntegrityError, match="ck_refunds_amount"):
        payments_conn.execute(refund(amount_cents=amount))


def test_payments_role_cannot_touch_app_data(payments_conn, app_engine):
    with pytest.raises(ProgrammingError, match="permission denied for schema app"):
        payments_conn.execute(text("SELECT * FROM app.orders"))
