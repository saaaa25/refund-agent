"""Facts read from the database, then judged by the real rules."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import insert, select

from refund_agent.app import seed as app_seed
from refund_agent.app.models import RefundIntent, Ticket
from refund_agent.app.rules import Claim, Item, OrderFacts, decide, load_rules
from refund_agent.app.store import match_items, order_facts
from refund_agent.clock import FixedClock
from refund_agent.payments import seed as payments_seed
from refund_agent.payments.models import Refund, RefundedItem

NOW = datetime(2026, 1, 31, 12, tzinfo=UTC)


@pytest.fixture
def seeded(app_conn):
    app_seed.load(app_conn, NOW)
    return app_conn


def add_intent(conn, status, item_ids=(6,)):
    ticket_id = conn.scalar(insert(Ticket).values(customer_id=3, status="processing").returning(Ticket.id))
    conn.execute(
        insert(RefundIntent).values(
            ticket_id=ticket_id,
            order_id=1006,
            item_ids=list(item_ids),
            amount_cents=1700,
            idempotency_key="k",
            status=status,
            payment_ref="1" if status == "succeeded" else None,
            created_at=NOW,
        )
    )


def test_invariant_4_only_the_owner_gets_the_order(seeded):
    assert order_facts(seeded, customer_id=1, order_id=1001).order_id == 1001
    assert order_facts(seeded, customer_id=2, order_id=1001) is None
    assert order_facts(seeded, customer_id=1, order_id=424242) is None


# A pending refund may already be paid: "unknown" counts as refunded until proven otherwise.
@pytest.mark.parametrize(("status", "counts"), [("succeeded", True), ("pending", True), ("failed", False)])
def test_earlier_refunds_are_counted(seeded, status, counts):
    add_intent(seeded, status)
    facts = order_facts(seeded, customer_id=3, order_id=1006)
    assert facts.refunded_item_ids == ({6} if counts else set())
    assert facts.refunded_cents == (1700 if counts else 0)
    assert facts.customer_refund_dates == ((NOW,) if counts else ())


def test_refund_history_belongs_to_the_customer(seeded):
    assert len(order_facts(seeded, customer_id=5, order_id=1009).customer_refund_dates) == 3
    assert order_facts(seeded, customer_id=1, order_id=1001).customer_refund_dates == ()


@pytest.mark.parametrize(
    ("customer_id", "order_id", "item_ids", "reason", "outcome", "amount"),
    [
        (1, 1001, (1,), "damaged", "refund", 2300),
        (1, 1002, (2,), "damaged", "escalate", 12000),
        (2, 1003, (3,), "damaged", "refund", 5000),
        (2, 1004, (4,), "damaged", "refuse", None),
        (3, 1005, (5,), "changed_mind", "refuse", None),
        (3, 1006, (6, 7), "changed_mind", "refund", 2700),
        (4, 1007, (8,), "changed_mind", "escalate", None),
        (4, 1008, (9,), "not_received", "escalate", 2200),
        (5, 1009, (10,), "damaged", "escalate", 2900),
    ],
)
def test_each_seeded_order_shows_what_it_is_meant_to(seeded, customer_id, order_id, item_ids, reason, outcome, amount):
    facts = order_facts(seeded, customer_id, order_id)
    claim = Claim(reason=reason, item_ids=item_ids, confidence=0.95, opened=False)
    decision = decide(claim, facts, load_rules(), FixedClock(NOW))
    assert (decision.outcome, decision.amount_cents) == (outcome, amount)


def test_seeded_history_is_the_same_on_both_sides(seeded, payments_conn):
    for _ in range(2):
        app_seed.load(seeded, NOW + timedelta(days=1))
        payments_seed.load(payments_conn, NOW)
    intents = seeded.execute(
        select(RefundIntent.payment_ref, RefundIntent.idempotency_key, RefundIntent.amount_cents, RefundIntent.created_at)
        .order_by(RefundIntent.idempotency_key)
    ).all()
    refunds = payments_conn.execute(
        select(Refund.id, Refund.idempotency_key, Refund.amount_cents, Refund.created_at).order_by(Refund.idempotency_key)
    ).all()
    assert len(refunds) == 3
    assert [(ref, *rest) for ref, *rest in intents] == [(str(id), *rest) for id, *rest in refunds]
    items = sum(seeded.scalars(select(RefundIntent.item_ids)), [])
    assert sorted(items) == sorted(payments_conn.scalars(select(RefundedItem.order_item_id)))


# --- Matching the customer's words to items ---


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (["vitamins"], [1]),  # The order says "pack", the customer uses the plural.
        (["vitamin"], [1]),
        (["Wine Glasses"], [2]),
        (["wine glass"], [2]),
        (["sock"], [3]),
        (["socks", "vitamins"], [3, 1]),
        (["glass"], []),  # Two items: ask.
        (["glasses"], [2]),
        (["shoes"], []),
        (["s"], []),
        ([" "], []),
        (["socks", "shoes"], []),
    ],
)
def test_item_names_match_in_singular_and_plural(names, expected):
    items = [(1, "Vitamin pack"), (2, "Wine glasses set"), (3, "Merino socks"), (4, "Glass jar")]
    order = OrderFacts(1, 5000, 0, None, tuple(Item(id, 1000, name=name) for id, name in items))
    assert match_items(order, names, whole_order=False) == expected
