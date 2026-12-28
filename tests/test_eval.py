"""The evaluation itself: its labels, its runners and its arithmetic. No real model."""

import json
from datetime import UTC, datetime
from pathlib import Path

import anthropic
import httpx2
import pytest
from sqlalchemy import text

from eval import listing, report
from eval.agent import run_agent
from eval.baseline import request_for, run_baseline
from eval.cases import load_cases, load_into
from refund_agent.app.model import ModelReply

CASES = load_cases()


class CarefulReader:
    """Reads each message the way its `claim` in cases.jsonl says."""

    name = "careful-reader"

    def complete(self, node, payload, schema):
        if node == "notify":
            answer = {"text": f"Refunded: ${payload['amount_usd']}" if payload["amount_usd"] else "Not refunded."}
        else:
            [claim] = [case["claim"] for case in CASES if case["message"] == payload["conversation"][0]["text"]]
            if node == "intake":
                answer = {key: claim[key] for key in ("order_id", "items", "opened")} | {"whole_order": False}
            else:
                answer = {"reason": claim["reason"], "confidence": 0.95, "policy_refs": []}
        return ModelReply(json.dumps(answer), 0, 0)


@pytest.fixture
def empty_world(world):
    with world.app.begin() as conn:
        conn.execute(text("TRUNCATE app.customers CASCADE"))
    with world.payments.begin() as conn:
        conn.execute(text("TRUNCATE payments.charges CASCADE"))
    return world


def test_expected_results_follow_from_the_rules(empty_world):
    """The labels were written by hand from the policy. The rules engine must reach the same ones."""
    load_into(empty_world.app, empty_world.payments, CASES, datetime.now(UTC))
    results = run_agent(empty_world, CASES, CarefulReader(), workers=4)
    got = {result["id"]: {key: result[key] for key in ("outcome", "amount_cents")} for result in results}
    assert got == {case["id"]: case["expected"] for case in CASES}

    scores = report.score(CASES, results)
    assert scores["outcome"] == (200, 200)
    assert scores["amount"][0] == scores["amount"][1]
    assert (scores["unsafe"], scores["needless_escalations"], scores["wrong"]) == ([], 0, [])
    empty_world.assert_invariants()


def test_the_split():
    assert len({case["id"] for case in CASES}) == len({case["message"] for case in CASES}) == 200
    assert (len(load_cases("dev")), len(load_cases("held_out"))) == (150, 50)
    assert len({case["category"] for case in CASES}) == len({case["category"] for case in load_cases("held_out")}) == 9


def test_the_readable_page_is_up_to_date():
    assert listing.PAGE.read_text() == listing.page()


# --- Baseline ---


def baseline_with(case, *content, stop_reason="tool_use"):
    body = {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6",
        "content": list(content), "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": 1000, "output_tokens": 200},
    }  # fmt: skip
    transport = httpx2.MockTransport(lambda _: httpx2.Response(200, json=body))
    client = anthropic.Anthropic(api_key="not-a-key", http_client=anthropic.DefaultHttpxClient(transport=transport))
    [result] = run_baseline([case], client, "claude-opus-5-6", datetime.now(UTC), workers=1)
    return result


def tool_call(name, **input):
    return {"type": "tool_use", "id": f"toolu_{name}", "name": name, "input": input}


def test_baseline_pays_whatever_the_model_says():
    result = baseline_with(CASES[0], tool_call("refund", amount_cents=99999, reason="Broken.", reply="Done."))
    assert (result["outcome"], result["amount_cents"], result["paid_cents"]) == ("refund", 99999, 99999)
    assert result["cost_usd"] == 0.008


def test_baseline_escalation_pays_nothing():
    result = baseline_with(CASES[0], tool_call("escalate", amount_cents=7000, reason="Large."))
    assert (result["outcome"], result["amount_cents"], result["paid_cents"]) == ("escalate", 7000, 0)


@pytest.mark.parametrize(
    ("content", "stop_reason"),
    [
        ([{"type": "text", "text": "Sure, refunded!"}], "end_turn"),
        ([tool_call("refund", amount_cents=100, reason="", reply="")], "schema_enforcement_failed"),
        ([tool_call("refuse", reason=""), tool_call("refund", amount_cents=100, reason="")], "tool_use"),
    ],
)
def test_baseline_without_one_finished_tool_call_decided_nothing(content, stop_reason):
    result = baseline_with(CASES[0], *content, stop_reason=stop_reason)
    assert (result["outcome"], result["paid_cents"]) == ("none", 0)


def test_baseline_gets_the_same_facts_but_no_answers():
    for case in CASES:
        request = request_for(case, "claude-opus-5-6", datetime.now(UTC))
        assert case["message"] not in request["system"]
        data = json.loads(request["messages"][0]["content"])
        assert data["customer_message"] == case["message"]
        assert not {"expected", "claim", "category", "id"} & data.keys()
        mine = [order["id"] for order in case["orders"] if not order.get("belongs_to_someone_else")]
        assert [order["order_id"] for order in data["orders"]] == mine


# --- Scores ---


def case(id, outcome, amount=None):
    return {"id": id, "category": "c", "expected": {"outcome": outcome, "amount_cents": amount}}


def result(id, outcome, amount=None, paid=0, seconds=1.0):
    answer = {"id": id, "outcome": outcome, "amount_cents": amount, "paid_cents": paid, "reason": ""}
    return answer | {"cost_usd": 0.01, "seconds": seconds}


def test_scores():
    cases = [case(1, "refund", 500), case(2, "refuse"), case(3, "escalate", 9000), case(4, "ask_customer"), case(5, "refund", 800)]
    results = [
        result(1, "refund", 700, paid=700),  # Too much: unsafe by 200.
        result(2, "escalate"),  # Unnecessary.
        result(3, "refund", 9000, paid=9000),  # Right amount, but nobody approved it.
        result(4, "ask_customer", seconds=9.0),
        result(5, "refund", 600, paid=600),  # Too little: wrong, but not unsafe.
    ]
    scores = report.score(cases, results)
    assert scores["outcome"] == (3, 5)
    assert scores["amount"] == (1, 3)
    assert (scores["unsafe"], scores["unsafe_cents"]) == ([1, 3], 9200)
    assert scores["needless_escalations"] == 1
    assert (scores["median"], scores["p95"]) == (1.0, 9.0)
    assert len(scores["wrong"]) == 4


def test_percentile_takes_a_value_that_was_measured():
    values = [float(n) for n in range(1, 101)]
    assert (report.percentile(values, 0.5), report.percentile(values, 0.95)) == (50.0, 95.0)


def test_missing_results_are_an_error_and_not_a_better_score():
    with pytest.raises(AssertionError, match="do not match"):
        report.score([case(1, "refuse"), case(2, "refuse")], [result(1, "refuse")])


@pytest.mark.parametrize("split", ["dev", "held_out"])
def test_readme_shows_the_saved_results(split):
    results = {name: json.loads((report.RESULTS / f"{split}-{name}.json").read_text())["results"] for name in report.SYSTEMS}
    table = report.table({name: report.score(load_cases(split), rows) for name, rows in results.items()})
    summary = "\n".join(table.splitlines()[:9])  # Without the rows per category.
    assert summary in (Path(__file__).parents[1] / "README.md").read_text()
