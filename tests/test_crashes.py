"""Kill the worker at every named point, let another one take over, and check every invariant."""

from dataclasses import replace

import pytest

from refund_agent.app.crash import CRASH_POINTS
from world import CRASH_EXIT_CODE, FAST

REFUND = (1, "My mug from order 1001 arrived broken.", "refunded", 1)
REFUSAL = (2, "The jacket from order 1004 arrived broken.", "refused", 1)
QUESTION = (1, "My mug arrived broken.", "waiting_customer", 1)
REVIEW = (1, "The headphones in order 1002 are broken.", "waiting_review", 0)

PATHS = {
    "after_ask_customer": [QUESTION],
    "after_decide": [REFUND, REFUSAL, QUESTION, REVIEW],
    "after_notify": [REFUND, REFUSAL],
    "before_job_done": [REFUND, REFUSAL, QUESTION, REVIEW],
}


@pytest.mark.parametrize(
    ("point", "path"),
    # test_reviews.py covers what happens after a verdict.
    [(point, path) for point in CRASH_POINTS if point != "after_await_approval" for path in PATHS.get(point, [REFUND])]
)
def test_crash_and_recovery(world, point, path):
    customer_id, message, status, replies = path
    ticket_id = world.open_ticket(customer_id, message)

    crashed = world.start_worker(crash_at=point)
    crashed.join(timeout=20)
    assert crashed.exitcode == CRASH_EXIT_CODE, "the worker never reached this point"
    assert world.value("SELECT status FROM app.jobs WHERE ticket_id = :id", id=ticket_id) == "running"

    world.work_until_idle()
    assert world.status(ticket_id) == status
    assert len(world.replies(ticket_id)) == replies
    assert world.value("SELECT count(*) FROM app.decisions WHERE ticket_id = :id", id=ticket_id) == 1
    assert world.paid(1001) == ([2300] if status == "refunded" else [])
    assert "job_recovered" in world.event_types(ticket_id)
    world.assert_invariants()


@pytest.mark.parametrize(("point", "paid"), [("before_payment_call", []), ("after_payment_commits", [2300])])
def test_the_gap_between_the_two_databases_is_real(world, point, paid):
    """Right after the crash the app cannot tell whether the money moved."""
    world.open_ticket(1, REFUND[1])
    world.start_worker(crash_at=point).join(timeout=20)
    assert world.value("SELECT status FROM app.refund_intents WHERE order_id = 1001") == "pending"
    assert world.paid(1001) == paid
    world.work_until_idle()
    assert world.paid(1001) == [2300]
    world.assert_invariants()


def test_finished_nodes_do_not_run_again(world):
    ticket_id = world.open_ticket(1, REFUND[1])
    world.start_worker(crash_at="before_payment_call").join(timeout=20)
    world.work_until_idle()
    calls = world.rows("SELECT node FROM app.model_calls WHERE ticket_id = :id ORDER BY id", id=ticket_id)
    assert [row.node for row in calls] == ["intake", "assess", "notify"]


def test_a_reply_sent_while_the_asking_worker_is_dead_is_not_lost(world):
    ticket_id = world.open_ticket(1, QUESTION[1])
    world.start_worker(crash_at="after_ask_customer").join(timeout=20)
    world.reply(1, ticket_id, "It was order 1001.")
    # Recovering the first job must not put the ticket back to "waiting_customer".
    world.start_worker(max_jobs=1).join(timeout=20)
    assert world.status(ticket_id) == "processing"
    world.work_until_idle(workers=2)
    assert world.status(ticket_id) == "refunded"
    assert len(world.replies(ticket_id)) == 2
    world.assert_invariants()


def test_a_ticket_that_keeps_crashing_ends_with_a_reviewer(world):
    settings = replace(FAST, max_attempts=2)
    ticket_id = world.open_ticket(1, REFUND[1])
    for _ in range(2):
        world.start_worker(crash_at="after_payment_commits", settings=settings).join(timeout=20)
    world.work_until_idle(settings=settings)
    assert world.status(ticket_id) == "waiting_review"
    assert world.event_types(ticket_id)[-1] == "job_gave_up"
    assert world.paid(1001) == [2300]
    # The unresolved payment stays visible as pending; it is not reported as failed.
    assert world.value("SELECT status FROM app.refund_intents WHERE order_id = 1001") == "pending"
    world.assert_invariants()
