"""Faults that need precise timing: lost answers, stalled workers, races, bad model output."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import httpx2
import pytest
from sqlalchemy import text

from refund_agent.app import queue, workflow
from refund_agent.app.model import FakeModel, ModelReply
from refund_agent.app.payments_client import PaymentsClient
from refund_agent.app.worker import Worker
from world import FAST, whole_policy

MUG = "My mug from order 1001 arrived broken."


def make_worker(world, *, model=None, payments=None, settings=FAST):
    payments = payments or PaymentsClient(world.payments_url)
    return Worker(world.app_url, payments, model or FakeModel(), whole_policy(), settings)


class LosesAnswers(PaymentsClient):
    """The payment goes through, but the answer never arrives."""

    def __init__(self, url, times):
        super().__init__(url)
        self.times = times

    def _post(self, *args, **kwargs):
        response = super()._post(*args, **kwargs)
        if self.times:
            self.times -= 1
            raise httpx2.ReadTimeout("answer lost")
        return response


def test_timeout_is_unknown_and_retried_with_the_same_key(world):
    ticket_id = world.open_ticket(1, MUG)
    with make_worker(world, payments=LosesAnswers(world.payments_url, times=3)) as worker:
        worker.run(stop_when_idle=True)
    assert world.status(ticket_id) == "refunded"
    assert world.paid(1001) == [2300]
    assert world.event_types(ticket_id).count("job_retry_scheduled") == 3
    world.assert_invariants()


def test_endless_timeouts_end_with_a_reviewer(world):
    ticket_id = world.open_ticket(1, MUG)
    settings = replace(FAST, max_attempts=3)
    with make_worker(world, payments=PaymentsClient("http://127.0.0.1:9"), settings=settings) as worker:
        worker.run(stop_when_idle=True)
    assert world.status(ticket_id) == "waiting_review"
    assert world.value("SELECT status FROM app.refund_intents WHERE order_id = 1001") == "pending"
    world.assert_invariants()


def test_backoff_doubles_and_is_capped():
    settings = replace(FAST, backoff_seconds=1, max_backoff_seconds=10)
    assert [settings.backoff(attempts) for attempts in (1, 2, 3, 4, 5, 60)] == [1, 2, 4, 8, 10, 10]


def test_worker_that_lost_its_lease_changes_nothing(world):
    """Worker A stalls right after paying. B takes over and finishes. Then A wakes up."""
    ticket_id = world.open_ticket(1, MUG)

    class Stalls(PaymentsClient):
        def _post(self, *args, **kwargs):
            response = super()._post(*args, **kwargs)
            with world.app.begin() as conn:
                conn.execute(text("UPDATE app.jobs SET lease_until = now() - interval '1 second'"))
            world.work_until_idle()
            return response

    # A long lease keeps A's heartbeat from renewing it during the stall.
    with make_worker(world, payments=Stalls(world.payments_url), settings=replace(FAST, lease_seconds=60)) as worker:
        worker.run(stop_when_idle=True)
    assert world.status(ticket_id) == "refunded"
    assert world.paid(1001) == [2300]
    assert len(world.replies(ticket_id)) == 1
    assert world.event_types(ticket_id).count("job_done") == 1
    world.assert_invariants()


def test_heartbeat_keeps_a_slow_job(world):
    ticket_id = world.open_ticket(1, MUG)
    lease_is_valid = []

    class Slow(PaymentsClient):
        def _post(self, *args, **kwargs):
            time.sleep(FAST.lease_seconds * 2)
            lease_is_valid.append(world.value("SELECT lease_until > now() FROM app.jobs"))
            return super()._post(*args, **kwargs)

    with make_worker(world, payments=Slow(world.payments_url)) as worker:
        worker.run(stop_when_idle=True)
    assert lease_is_valid == [True]
    assert world.status(ticket_id) == "refunded"
    assert "job_recovered" not in world.event_types(ticket_id)


def test_two_tickets_for_one_item_that_both_decided_to_refund(world, monkeypatch):
    """Both pass the rules before either has recorded an intent: the worst case for a double payment."""
    first, second = world.open_ticket(1, MUG), world.open_ticket(1, MUG)
    barrier = Barrier(2)
    real_key = workflow.refund_key

    def wait_for_the_other(order_id, item_ids):
        barrier.wait(timeout=10)  # After "decide" and before the intent is written.
        return real_key(order_id, item_ids)

    monkeypatch.setattr(workflow, "refund_key", wait_for_the_other)

    def work(_):
        with make_worker(world) as worker:
            worker.run(max_jobs=1)

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(work, range(2)))
    world.work_until_idle()

    decisions = world.rows("SELECT outcome FROM app.decisions WHERE job_id IS NOT NULL")
    assert [row.outcome for row in decisions] == ["refund", "refund"], "the race did not happen"
    assert sorted([world.status(first), world.status(second)]) == ["refunded", "refused"]
    assert world.paid(1001) == [2300]
    world.assert_invariants()


def test_many_tickets_for_the_same_items_at_once(world):
    ids = [world.open_ticket(1, MUG) for _ in range(12)]
    world.work_until_idle(workers=4)
    assert sorted(world.status(id) for id in ids) == ["refunded"] + ["refused"] * 11
    assert world.paid(1001) == [2300]
    world.assert_invariants()


def test_overlapping_item_sets_pay_each_item_once(world):
    everything = "Everything in order 1006 arrived broken."
    one = 'The "notebook" from order 1006 arrived broken.'
    ids = [world.open_ticket(3, message) for message in (everything, one) * 3]
    world.work_until_idle(workers=4)
    assert "processing" not in {world.status(id) for id in ids}
    assert sum(world.paid(1006)) <= 3200
    world.assert_invariants()


class Scripted(FakeModel):
    """Returns the given text for one node, then falls back to the fake model."""

    def __init__(self, node, *texts):
        self.node, self.texts = node, list(texts)

    def complete(self, node, payload, schema):
        if node == self.node and self.texts:
            return ModelReply(self.texts.pop(0), 1, 1)
        return super().complete(node, payload, schema)


@pytest.mark.parametrize("node", ["intake", "assess"])
@pytest.mark.parametrize(("bad_answers", "status"), [(1, "refunded"), (2, "waiting_review")])
def test_invalid_model_output_is_retried_once_then_escalated(world, node, bad_answers, status):
    ticket_id = world.open_ticket(1, MUG)
    with make_worker(world, model=Scripted(node, *["not json"] * bad_answers)) as worker:
        worker.run(stop_when_idle=True)
    assert world.status(ticket_id) == status
    world.assert_invariants()


@pytest.mark.parametrize(("bad_answers", "status"), [(1, "refunded"), (2, "waiting_review")])
def test_citing_a_section_it_was_not_given_is_invalid_output(world, bad_answers, status):
    ticket_id = world.open_ticket(1, MUG)
    answer = json.dumps({"reason": "damaged", "confidence": 1, "policy_refs": ["2.1", "9.9"]})
    with make_worker(world, model=Scripted("assess", *[answer] * bad_answers)) as worker:
        worker.run(stop_when_idle=True)
    assert world.status(ticket_id) == status
    world.assert_invariants()


def test_model_sees_both_sides_of_the_conversation(world):
    """Without the question, an answer such as "Yes" means nothing."""
    seen = []

    class Recorder(FakeModel):
        def complete(self, node, payload, schema):
            seen.append((node, payload))
            return super().complete(node, payload, schema)

    ticket_id = world.open_ticket(1, "My mug arrived broken.")
    with make_worker(world, model=Recorder()) as worker:
        worker.run(stop_when_idle=True)
        world.reply(1, ticket_id, "It was order 1001.")
        seen.clear()
        worker.run(stop_when_idle=True)
    [question, _] = world.replies(ticket_id)
    conversation = [
        {"from": "customer", "text": "My mug arrived broken."},
        {"from": "agent", "text": question},
        {"from": "customer", "text": "It was order 1001."},
    ]
    assert [payload["conversation"] for node, payload in seen if node in ("intake", "assess")] == [conversation] * 2


def test_policy_is_searched_with_the_customers_words(world):
    searched = []
    ticket_id = world.open_ticket(1, MUG)
    with make_worker(world) as worker:
        worker.find_policy = lambda text: searched.append(text) or [{"id": "2.1", "title": "T", "text": "Only this."}]
        worker.run(stop_when_idle=True)
    assert searched == [MUG]
    assert world.status(ticket_id) == "refunded"


def test_invariant_5_model_cannot_add_an_amount(world):
    ticket_id = world.open_ticket(1, MUG)
    answer = json.dumps({"reason": "damaged", "confidence": 1, "policy_refs": [], "amount_cents": 999999})
    with make_worker(world, model=Scripted("assess", answer, answer)) as worker:
        worker.run(stop_when_idle=True)
    assert world.status(ticket_id) == "waiting_review"
    assert world.paid(1001) == []


@pytest.mark.parametrize("lie", ["We refunded you $500.00!", "All done.", "Refund of $23.00 and a gift of $10.00."])
def test_reply_that_contradicts_the_decision_is_replaced(world, lie):
    ticket_id = world.open_ticket(1, MUG)
    answer = json.dumps({"text": lie})
    with make_worker(world, model=Scripted("notify", answer, answer)) as worker:
        worker.run(stop_when_idle=True)
    [reply] = world.replies(ticket_id)
    assert reply != lie and "$23.00" in reply
    assert world.status(ticket_id) == "refunded"


def test_invariant_3_an_escalated_decision_cannot_be_paid_without_approval(world):
    ticket_id = world.open_ticket(1, "The headphones in order 1002 are broken.")
    with make_worker(world) as worker:
        job = queue.claim(world.app, 30)
        worker.run_graph(job)
        decision_id = world.value("SELECT id FROM app.decisions WHERE ticket_id = :id", id=ticket_id)
        with pytest.raises(workflow.NotApproved):
            workflow.execute_refund({"decision_id": decision_id}, worker.context(job))
    assert world.value("SELECT count(*) FROM app.refund_intents WHERE order_id = 1002") == 0
    assert world.paid(1002) == []
