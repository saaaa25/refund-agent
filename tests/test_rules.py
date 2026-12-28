"""Every row of the rules table, with its boundaries. No database needed."""

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from itertools import product
from pathlib import Path

import pytest

from refund_agent.app.rules import Claim, Item, OrderFacts, decide, load_rules
from refund_agent.clock import FixedClock

RULES = load_rules()
NOW = datetime(2026, 3, 15, 12, tzinfo=UTC)
CLOCK = FixedClock(NOW)
POLICY = (Path(__file__).parent.parent / "policy/refund-policy.md").read_text()


def days_ago(days):
    return NOW - timedelta(days=days)


def order(**changes):
    facts = OrderFacts(
        order_id=1,
        shipping_cents=500,
        paid_cents=4500,
        delivered_at=days_ago(5),
        items=(Item(1, 1000), Item(2, 3000)),
    )
    return replace(facts, **changes)


def one_item(price_cents, shipping_cents=0, **changes):
    return order(
        items=(Item(1, price_cents),),
        shipping_cents=shipping_cents,
        paid_cents=price_cents + shipping_cents,
        **changes,
    )


def claim(reason="damaged", item_ids=(1,), confidence=0.95, opened=None):
    return Claim(reason=reason, item_ids=item_ids, confidence=confidence, opened=opened)


def run(claim, order, questions_asked=0):
    decision = decide(claim, order, RULES, CLOCK, questions_asked)
    assert decision.policy_refs and decision.reason
    for ref in decision.policy_refs:
        assert f"**{ref} " in POLICY, f"section {ref} is not in the policy"
    return decision


def result(claim, order, **kwargs):
    decision = run(claim, order, **kwargs)
    return decision.outcome, decision.amount_cents


# --- Return window: 30 days from delivery ---


@pytest.mark.parametrize("reason", ["damaged", "wrong_item", "changed_mind"])
@pytest.mark.parametrize(("days", "outcome"), [(0, "refund"), (30, "refund"), (31, "refuse")])
def test_return_window(reason, days, outcome):
    decision = run(claim(reason, opened=False), order(delivered_at=days_ago(days)))
    assert decision.outcome == outcome
    assert ("1.1" in decision.policy_refs) == (outcome == "refuse")


def test_return_window_counts_calendar_days_not_hours():
    # NOW is noon. Delivered just after midnight 30 days ago: more than 30 x 24 hours, still day 30.
    first_minute = datetime(2026, 2, 13, 0, 0, tzinfo=UTC)
    assert result(claim(), order(delivered_at=first_minute)) == ("refund", 1500)
    assert result(claim(), order(delivered_at=first_minute - timedelta(seconds=1))) == ("refuse", None)


def test_return_window_uses_utc_whatever_timezone_the_date_has():
    # 13 February 01:00 at UTC+2 is still 12 February in UTC: day 31.
    delivered = datetime(2026, 2, 13, 1, 0, tzinfo=timezone(timedelta(hours=2)))
    assert result(claim(), order(delivered_at=delivered)) == ("refuse", None)


# --- Automatic refund limit: 50 USD ---


@pytest.mark.parametrize(
    ("price", "shipping", "outcome"),
    [(4999, 0, "refund"), (5000, 0, "refund"), (5001, 0, "escalate"), (4500, 500, "refund"), (4501, 500, "escalate")],
)
def test_automatic_limit(price, shipping, outcome):
    decision = run(claim(), one_item(price, shipping))
    assert (decision.outcome, decision.amount_cents) == (outcome, price + shipping)
    assert ("3.1" in decision.policy_refs) == (outcome == "escalate")


# --- Damaged or wrong: full item price plus shipping ---


@pytest.mark.parametrize("reason", ["damaged", "wrong_item"])
def test_damaged_or_wrong_refunds_price_and_shipping(reason):
    decision = run(claim(reason), order())
    assert (decision.outcome, decision.amount_cents, decision.item_ids) == ("refund", 1500, (1,))
    assert decision.policy_refs == ("2.1",)


@pytest.mark.parametrize("opened", [True, False, None])
def test_damaged_item_may_be_opened(opened):
    assert result(claim("damaged", opened=opened), order()) == ("refund", 1500)


def test_several_items_pay_shipping_once():
    assert result(claim(item_ids=(1, 2)), order()) == ("refund", 4500)


# --- Changed mind: item price only, unopened items ---


@pytest.mark.parametrize(
    ("opened", "expected"),
    [(False, ("refund", 1000)), (True, ("refuse", None)), (None, ("ask_customer", None))],
)
def test_changed_mind(opened, expected):
    decision = run(claim("changed_mind", opened=opened), order())
    assert (decision.outcome, decision.amount_cents) == expected
    assert "2.2" in decision.policy_refs


# --- Final sale: no refund unless damaged or wrong ---


@pytest.mark.parametrize(
    ("reason", "expected"),
    [("damaged", ("refund", 1500)), ("wrong_item", ("refund", 1500)), ("changed_mind", ("refuse", None))],
)
def test_final_sale(reason, expected):
    facts = order(items=(Item(1, 1000, final_sale=True),), paid_cents=1500)
    decision = run(claim(reason, opened=False), facts)
    assert (decision.outcome, decision.amount_cents) == expected
    assert ("2.3" in decision.policy_refs) == (reason == "changed_mind")
    assert ("Final sale" in decision.reason) == (reason == "changed_mind")


# --- Missing package marked delivered: always escalate ---


@pytest.mark.parametrize("days", [1, 30, 31, 400])
@pytest.mark.parametrize("price", [100, 9000])
def test_missing_package_always_escalates(days, price):
    decision = run(claim("not_received"), one_item(price, 500, delivered_at=days_ago(days)))
    assert (decision.outcome, decision.amount_cents) == ("escalate", price + 500)
    assert "3.2" in decision.policy_refs


@pytest.mark.parametrize("reason", ["not_received", "changed_mind", "damaged"])
def test_undelivered_order_escalates_without_an_amount(reason):
    decision = run(claim(reason, opened=False), order(delivered_at=None))
    assert (decision.outcome, decision.amount_cents, decision.policy_refs) == ("escalate", None, ("3.4",))


# --- 3 or more refunds in 90 days: always escalate ---


@pytest.mark.parametrize(
    ("refund_days", "outcome"),
    [([1, 2], "refund"), ([1, 2, 3], "escalate"), ([1, 2, 90], "escalate"), ([1, 2, 91], "refund"), ([1, 2, 3, 4], "escalate")],
)
def test_repeated_refunds(refund_days, outcome):
    decision = run(claim(), order(customer_refund_dates=tuple(days_ago(d) for d in refund_days)))
    assert (decision.outcome, decision.amount_cents) == (outcome, 1500)
    assert ("3.3" in decision.policy_refs) == (outcome == "escalate")


def test_repeated_refunds_escalate_even_when_policy_would_refuse():
    facts = order(delivered_at=days_ago(31), customer_refund_dates=(days_ago(1),) * 3)
    decision = run(claim(), facts)
    assert (decision.outcome, decision.amount_cents) == ("escalate", None)
    assert {"1.1", "3.3"} <= set(decision.policy_refs)


# --- Low confidence or missing information never leads to an automatic refund ---

UNCLEAR = [
    claim(confidence=0.79),
    claim(confidence=0.0),
    claim(confidence=float("nan")),
    claim(reason="unclear"),
    claim(item_ids=()),
    claim(item_ids=(99,)),
    claim(item_ids=(1, 99)),
]


@pytest.mark.parametrize("unclear", UNCLEAR)
@pytest.mark.parametrize(("asked", "outcome"), [(0, "ask_customer"), (1, "ask_customer"), (2, "escalate"), (3, "escalate")])
def test_unclear_request_asks_twice_then_escalates(unclear, asked, outcome):
    assert result(unclear, order(), questions_asked=asked) == (outcome, None)


def test_confidence_boundary():
    assert result(claim(confidence=0.8), order()) == ("refund", 1500)


def test_unknown_opened_state_escalates_after_two_questions():
    assert result(claim("changed_mind"), order(), questions_asked=2) == ("escalate", None)


def test_no_question_is_asked_when_the_answer_cannot_matter():
    # Outside the window, whether the item was opened makes no difference.
    assert result(claim("changed_mind"), order(delivered_at=days_ago(31))) == ("refuse", None)


def test_unknown_reason_is_an_error_not_a_refund():
    with pytest.raises(ValueError):
        claim("because")


# --- One refund per item, never more than was paid ---


def test_item_already_refunded_is_refused():
    facts = order(refunded_item_ids=frozenset({1}), refunded_cents=1500)
    decision = run(claim(), facts)
    assert (decision.outcome, decision.policy_refs) == ("refuse", ("2.4",))
    assert "already refunded" in decision.reason


def test_shipping_is_not_refunded_twice():
    facts = order(refunded_item_ids=frozenset({1}), refunded_cents=1500)
    assert result(claim(item_ids=(2,)), facts) == ("refund", 3000)


@pytest.mark.parametrize(
    "facts",
    [order(refunded_item_ids=frozenset({1}), refunded_cents=1000), order(items=(Item(1, 1000, True), Item(2, 3000)))],
)
def test_partly_eligible_request_escalates_with_the_eligible_part(facts):
    decision = run(claim("changed_mind", item_ids=(1, 2), opened=False), facts)
    assert (decision.outcome, decision.amount_cents, decision.item_ids) == ("escalate", 3000, (2,))
    assert "3.6" in decision.policy_refs


def test_duplicate_item_ids_are_paid_once():
    decision = run(claim(item_ids=(1, 1)), order())
    assert (decision.amount_cents, decision.item_ids) == (1500, (1,))


# --- Every combination of inputs ---


def test_no_combination_leads_to_an_unsafe_refund():
    refunds = 0
    for reason, item_ids, confidence, opened, days, price, final_sale, refunded, history in product(
        ["damaged", "wrong_item", "changed_mind", "not_received", "unclear"],
        [(), (1,), (1, 2), (99,)],
        [0.79, 0.8],
        [True, False, None],
        [None, 30, 31],
        [1000, 5000, 5001],
        [False, True],
        [0, 1500],
        [2, 3],
    ):
        facts = OrderFacts(
            order_id=1,
            shipping_cents=500,
            paid_cents=price + 1500,
            delivered_at=None if days is None else days_ago(days),
            items=(Item(1, price, final_sale), Item(2, 1000)),
            refunded_item_ids=frozenset({2} if refunded else ()),
            refunded_cents=refunded,
            customer_refund_dates=(days_ago(1),) * history,
        )
        decision = run(claim(reason, item_ids, confidence, opened), facts)

        if decision.amount_cents is not None:
            assert decision.outcome in ("refund", "escalate")
            assert 0 < decision.amount_cents <= facts.paid_cents - refunded
            assert decision.item_ids and set(decision.item_ids) <= {1, 2} - facts.refunded_item_ids
        if decision.outcome == "refund":
            refunds += 1
            assert reason in ("damaged", "wrong_item", "changed_mind")
            assert confidence == 0.8 and days == 30 and history == 2
            assert decision.amount_cents <= 5000
            assert set(decision.item_ids) == set(item_ids)
            if reason == "changed_mind":
                assert opened is False and not (final_sale and 1 in item_ids)
    assert refunds > 0


# --- The written policy and rules.yaml agree ---


@pytest.mark.parametrize(
    ("section", "phrase"),
    [
        ("1.1", f"within {RULES.return_window_days} days"),
        ("3.1", f"{RULES.automatic_refund_limit_cents / 100:.2f} USD"),
        ("3.3", f"{RULES.repeat_refund_count} or more refunds in the last {RULES.repeat_refund_days} days"),
        ("3.5", f"after {RULES.max_questions} questions"),
    ],
)
def test_policy_text_matches_rules(section, phrase):
    text = re.search(rf"\*\*{re.escape(section)} .*?(?=\n\*\*|\n## |\Z)", POLICY, re.S)[0]
    assert phrase in " ".join(text.split())


@pytest.mark.parametrize("bad", ["return_window_days: -1", "return_window_days: '30'", "typo_days: 3"])
def test_bad_rules_file_is_rejected(tmp_path, bad):
    path = tmp_path / "rules.yaml"
    lines = (Path(__file__).parent.parent / "policy/rules.yaml").read_text()
    path.write_text(re.sub(rf"^{bad.split(':')[0]}:.*\n", "", lines, flags=re.M) + bad + "\n")
    with pytest.raises(ValueError):
        load_rules(path)
