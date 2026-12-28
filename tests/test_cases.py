"""The hand-written cases, end to end: queue, worker processes, policy retrieval, payments."""

import json
import os
import time

import pytest

from cases import CASES
from refund_agent.app.model import ModelReply
from refund_agent.app.policy import PolicySearch
from refund_agent.app.worker import Settings, model_from_env


class CarefulReader:
    """Answers with the reading written down next to each case."""

    name = "careful-reader"

    def complete(self, node, payload, schema):
        if node == "notify":
            answer = {"text": f"Refunded: ${payload['amount_usd']}" if payload["amount_usd"] else "Not refunded."}
        else:
            said = [turn["text"] for turn in payload["conversation"] if turn["from"] == "customer"]
            [case] = [case for case in CASES if case.messages[: len(said)] == tuple(said)]
            if node == "intake":
                answer = case.intents[len(said) - 1]
            else:
                answer = {"reason": case.reason, "confidence": 0.95, "policy_refs": [payload["policy"][0]["id"]]}
        return ModelReply(json.dumps(answer), 0, 0)


def run_cases(world, workers, settings, timeout):
    """All cases at once, so a slow model costs little time. Returns one row per case."""
    started = time.monotonic()
    ids = [world.open_ticket(case.customer_id, case.messages[0]) for case in CASES]
    for round in range(1, max(len(case.messages) for case in CASES) + 1):
        world.work_until_idle(workers=workers, settings=settings, timeout=timeout)
        for case, id in zip(CASES, ids, strict=True):
            if round < len(case.messages) and world.status(id) == "waiting_customer":
                world.reply(case.customer_id, id, case.messages[round])

    print()
    failures = []
    for case, id in zip(CASES, ids, strict=True):
        [(paid,)] = world.rows(
            "SELECT coalesce(sum(amount_cents), 0) FROM app.refund_intents WHERE ticket_id = :id AND status = 'succeeded'", id=id
        )
        proposed = world.value("SELECT amount_cents FROM app.decisions WHERE ticket_id = :id ORDER BY id DESC LIMIT 1", id=id)
        rounds = world.value("SELECT count(*) FROM app.messages WHERE ticket_id = :id AND role = 'customer'", id=id)
        ok = (world.status(id), paid, rounds) == (case.status, case.paid_cents, len(case.messages))
        if case.status == "waiting_review":
            ok = ok and proposed == case.proposed_cents
        print(f"{'ok  ' if ok else 'FAIL'} {case.name}: {world.status(id)}, paid {paid / 100:.2f}")
        if not ok:
            failures.append(case.name)
            for event in world.rows("SELECT type, payload FROM app.events WHERE ticket_id = :id AND type <> 'node' ORDER BY id", id=id):
                print(f"       {event.type}: {json.dumps(event.payload)}")
        for reply in world.replies(id):
            print(f"       agent: {reply}")
    [calls] = world.rows(
        "SELECT count(*) AS n, sum(input_tokens) AS input, sum(output_tokens) AS output, sum(cost_usd) AS cost,"
        " percentile_disc(0.5) WITHIN GROUP (ORDER BY latency_ms) AS median, max(latency_ms) AS slowest,"
        " string_agg(DISTINCT model, ', ') AS model FROM app.model_calls"
    )
    print(
        f"{len(CASES) - len(failures)} of {len(CASES)} cases as expected. {calls.model}: {calls.n} calls, "
        f"{calls.input} tokens in, {calls.output} out, ${calls.cost}, "
        f"median {calls.median} ms, slowest {calls.slowest} ms. Total {time.monotonic() - started:.0f} s."
    )
    return failures


def test_there_are_ten_cases():
    assert len(CASES) == len({case.name for case in CASES}) == 10


def test_expected_outcomes_follow_from_the_rules(world):
    world.make_model, world.load_policy = CarefulReader, PolicySearch
    settings = Settings(lease_seconds=5, poll_seconds=0.02)
    assert run_cases(world, workers=2, settings=settings, timeout=60) == []
    world.assert_invariants()


@pytest.mark.live
def test_cases_with_the_real_model(world):
    """Costs money. Only `make cases` runs it."""
    env = os.environ | {"MODEL_PROVIDER": "anthropic"}
    model_from_env(env)  # Fail here, not in a worker, if a setting is missing.
    world.make_model, world.load_policy = lambda: model_from_env(env), PolicySearch
    settings = Settings(poll_seconds=0.2, max_attempts=3)
    assert run_cases(world, workers=5, settings=settings, timeout=300) == []
    world.assert_invariants()
