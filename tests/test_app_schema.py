"""Guarantees the app database enforces on its own, whatever the code does."""

import pytest
from alembic import command
from sqlalchemy import insert, text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError

from conftest import alembic_config
from refund_agent.app.models import (
    Approval,
    Customer,
    Decision,
    Event,
    Order,
    RefundIntent,
    Ticket,
)


@pytest.fixture
def ticket_id(app_conn):
    app_conn.execute(insert(Customer).values(id=1, name="Test", email="test@example.com"))
    app_conn.execute(
        insert(Order).values(id=1, customer_id=1, paid_cents=1000, shipping_cents=0, status="shipped")
    )
    return app_conn.scalar(
        insert(Ticket).values(customer_id=1, order_id=1, status="processing").returning(Ticket.id)
    )


def add_decision(conn, ticket_id, **values):
    row = {
        "ticket_id": ticket_id,
        "outcome": "refund",
        "amount_cents": 500,
        "item_ids": [1],
        "policy_refs": [],
        "reason": "r",
    }
    return conn.scalar(insert(Decision).values(row | values).returning(Decision.id))


def intent(ticket_id, **values):
    row = {
        "ticket_id": ticket_id,
        "order_id": 1,
        "item_ids": [1],
        "amount_cents": 500,
        "idempotency_key": "k",
        "status": "pending",
    }
    return insert(RefundIntent).values(row | values)


def test_migrations_match_models(app_engine, app_url):
    command.check(alembic_config("app", app_url))


def test_invariant_1_one_intent_per_idempotency_key(app_conn, ticket_id):
    app_conn.execute(intent(ticket_id))
    with pytest.raises(IntegrityError, match="uq_refund_intents_idempotency_key"):
        app_conn.execute(intent(ticket_id))


def test_invariant_3_one_verdict_per_decision(app_conn, ticket_id):
    decision_id = add_decision(app_conn, ticket_id, outcome="escalate")
    approval = insert(Approval).values(decision_id=decision_id, reviewer="reviewer")
    app_conn.execute(approval.values(verdict="approved"))
    with pytest.raises(IntegrityError, match="uq_approvals_decision_id"):
        app_conn.execute(approval.values(verdict="rejected"))


def test_invariant_5_agent_role_cannot_touch_payments(app_conn, payments_engine):
    with pytest.raises(ProgrammingError, match="permission denied for schema payments"):
        app_conn.execute(text("SELECT * FROM payments.refunds"))


def test_invariant_6_ticket_status_must_be_a_known_state(app_conn, ticket_id):
    with pytest.raises(IntegrityError, match="ck_tickets_status"):
        app_conn.execute(insert(Ticket).values(customer_id=1, status="lost"))


@pytest.mark.parametrize(
    ("outcome", "amount", "valid"),
    [
        ("refund", 500, True),
        ("refund", None, False),
        ("refund", 0, False),
        ("escalate", 500, True),
        ("escalate", None, True),
        ("escalate", -1, False),
        ("refuse", None, True),
        ("refuse", 500, False),
        ("ask_customer", None, True),
        ("ask_customer", 500, False),
    ],
)
def test_decision_amount_fits_outcome(app_conn, ticket_id, outcome, amount, valid):
    if valid:
        add_decision(app_conn, ticket_id, outcome=outcome, amount_cents=amount)
    else:
        with pytest.raises(IntegrityError, match="ck_decisions_amount"):
            add_decision(app_conn, ticket_id, outcome=outcome, amount_cents=amount)


def test_refund_names_its_items(app_conn, ticket_id):
    add_decision(app_conn, ticket_id, outcome="ask_customer", amount_cents=None, item_ids=[])
    with pytest.raises(IntegrityError, match="ck_decisions_items"):
        add_decision(app_conn, ticket_id, item_ids=[])


def test_refund_intent_names_its_items(app_conn, ticket_id):
    with pytest.raises(IntegrityError, match="ck_refund_intents_items"):
        app_conn.execute(intent(ticket_id, item_ids=[]))


def test_succeeded_intent_needs_a_payment_reference(app_conn, ticket_id):
    with pytest.raises(IntegrityError, match="ck_refund_intents_payment_ref"):
        app_conn.execute(intent(ticket_id, status="succeeded"))


@pytest.mark.parametrize("statement", ["UPDATE app.events SET type = 'x'", "DELETE FROM app.events"])
def test_events_are_append_only(app_conn, ticket_id, statement):
    app_conn.execute(insert(Event).values(ticket_id=ticket_id, type="node", payload={}))
    with pytest.raises(DBAPIError, match="append-only"):
        app_conn.execute(text(statement))
