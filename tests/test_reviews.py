"""A reviewer's verdict, from the paused workflow to the payment."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import partial
from threading import Barrier

import pytest

from refund_agent.app import reviews
from refund_agent.app.model import FakeModel
from world import CRASH_EXIT_CODE, FAST

HEADPHONES = "The headphones in order 1002 are broken."  # 120.00 USD: needs approval.


def paused_ticket(world, customer_id=1, message=HEADPHONES):
    ticket_id = world.open_ticket(customer_id, message)
    world.work_until_idle()
    assert world.status(ticket_id) == "waiting_review"
    return ticket_id


def jobs(world, ticket_id):
    return world.value("SELECT count(*) FROM app.jobs WHERE ticket_id = :id", id=ticket_id)


def test_approved_refund_is_paid_once(world):
    ticket_id = paused_ticket(world)
    assert world.paid(1002) == []
    world.review(ticket_id, "approved")
    assert world.status(ticket_id) == "processing"
    world.work_until_idle()
    assert world.status(ticket_id) == "refunded"
    assert world.paid(1002) == [12000]
    [reply] = world.replies(ticket_id)
    assert "$120.00" in reply
    # The workflow continued where it paused: nothing was read or assessed again.
    calls = world.rows("SELECT node FROM app.model_calls WHERE ticket_id = :id ORDER BY id", id=ticket_id)
    assert [row.node for row in calls] == ["intake", "assess", "notify"]
    world.assert_invariants()


def test_rejected_refund_is_refused_without_the_internal_note(world):
    ticket_id = paused_ticket(world)
    world.review(ticket_id, "rejected", note="Looks like fraud")
    world.work_until_idle()
    assert world.status(ticket_id) == "refused"
    assert world.paid(1002) == []
    [reply] = world.replies(ticket_id)
    assert "fraud" not in reply and "automatic limit" not in reply
    world.assert_invariants()


def test_same_verdict_twice_changes_nothing(world):
    ticket_id = paused_ticket(world)
    decision_id = world.decision_id(ticket_id)
    world.review(ticket_id, "approved")
    world.review(ticket_id, "approved")
    world.work_until_idle()
    world.review(ticket_id, "approved")
    assert world.status(ticket_id) == "refunded"
    assert jobs(world, ticket_id) == 2  # The request and one verdict.
    assert world.value("SELECT count(*) FROM app.approvals WHERE decision_id = :id", id=decision_id) == 1
    assert world.event_types(ticket_id).count("review") == 1
    assert world.paid(1002) == [12000]
    world.assert_invariants()


@pytest.mark.parametrize(("first", "second"), [("approved", "rejected"), ("rejected", "approved")])
def test_first_verdict_stands(world, first, second):
    ticket_id = paused_ticket(world)
    world.review(ticket_id, first)
    with pytest.raises(reviews.AlreadyReviewed):
        world.review(ticket_id, second)
    world.work_until_idle()
    with pytest.raises(reviews.AlreadyReviewed):
        world.review(ticket_id, second)
    assert world.paid(1002) == ([12000] if first == "approved" else [])
    world.assert_invariants()


@pytest.mark.parametrize("verdicts", [["approved"] * 6, ["approved", "rejected"] * 3])
def test_reviewers_acting_at_the_same_moment(world, verdicts):
    ticket_id = paused_ticket(world)
    barrier = Barrier(len(verdicts))

    def act(verdict):
        barrier.wait(timeout=10)
        try:
            world.review(ticket_id, verdict)
            return verdict
        except reviews.AlreadyReviewed:
            return None

    with ThreadPoolExecutor(len(verdicts)) as pool:
        accepted = {verdict for verdict in pool.map(act, verdicts) if verdict}
    assert len(accepted) == 1
    assert jobs(world, ticket_id) == 2
    world.work_until_idle(workers=3)
    approved = accepted == {"approved"}
    assert world.status(ticket_id) == ("refunded" if approved else "refused")
    assert world.paid(1002) == ([12000] if approved else [])
    assert len(world.replies(ticket_id)) == 1
    world.assert_invariants()


def test_escalation_without_an_amount_can_only_be_rejected(world):
    ticket_id = paused_ticket(world, 4, "The backpack from order 1007 arrived broken.")
    with pytest.raises(reviews.CannotReview):
        world.review(ticket_id, "approved")
    assert world.status(ticket_id) == "waiting_review"
    world.review(ticket_id, "rejected")
    world.work_until_idle()
    assert world.status(ticket_id) == "refused"
    world.assert_invariants()


def test_finished_tickets_cannot_be_reviewed(world):
    ticket_id = world.open_ticket(1, "My mug from order 1001 arrived broken.")
    world.work_until_idle()
    for verdict in ("approved", "rejected"):
        with pytest.raises(reviews.CannotReview):
            world.review(ticket_id, verdict)
    assert world.value("SELECT count(*) FROM app.approvals WHERE decision_id = :id", id=world.decision_id(ticket_id)) == 0


APPROVED_POINTS = [
    "after_await_approval", "before_payment_call", "after_payment_commits", "after_execute_refund",
    "before_app_commit", "after_confirm", "after_notify", "before_job_done",
]  # fmt: skip


@pytest.mark.parametrize(
    ("point", "verdict"),
    [(point, "approved") for point in APPROVED_POINTS]
    + [(point, "rejected") for point in ("after_await_approval", "after_notify", "before_job_done")],
)
def test_crash_after_the_verdict(world, point, verdict):
    ticket_id = paused_ticket(world)
    world.review(ticket_id, verdict)
    crashed = world.start_worker(crash_at=point)
    crashed.join(timeout=20)
    assert crashed.exitcode == CRASH_EXIT_CODE, "the worker never reached this point"
    world.work_until_idle()
    approved = verdict == "approved"
    assert world.status(ticket_id) == ("refunded" if approved else "refused")
    assert world.paid(1002) == ([12000] if approved else [])
    assert len(world.replies(ticket_id)) == 1
    assert world.value("SELECT count(*) FROM app.decisions WHERE ticket_id = :id", id=ticket_id) == 1
    world.assert_invariants()


@pytest.mark.parametrize("point", ["after_decide", "before_job_done"])
def test_verdict_that_arrives_while_the_first_worker_is_dead(world, point):
    """The decision is visible to the reviewer before the workflow has reached its pause."""
    ticket_id = world.open_ticket(1, HEADPHONES)
    world.start_worker(crash_at=point).join(timeout=20)
    world.review(ticket_id, "approved")
    world.work_until_idle(workers=2)
    assert world.status(ticket_id) == "refunded"
    assert world.paid(1002) == [12000]
    assert len(world.replies(ticket_id)) == 1
    world.assert_invariants()


def test_approving_again_retries_a_payment_that_never_got_an_answer(world):
    ticket_id = paused_ticket(world)
    world.review(ticket_id, "approved")
    payments_down = replace(world, payments_url="http://127.0.0.1:9")
    payments_down.work_until_idle(settings=replace(FAST, max_attempts=2))
    assert world.status(ticket_id) == "waiting_review"
    assert world.value("SELECT status FROM app.refund_intents WHERE order_id = 1002") == "pending"
    world.review(ticket_id, "approved")
    world.work_until_idle()
    assert world.status(ticket_id) == "refunded"
    assert world.paid(1002) == [12000]
    world.assert_invariants()


def test_automatic_refund_whose_payment_got_no_answer_can_be_retried_but_not_rejected(world):
    ticket_id = world.open_ticket(1, "My mug from order 1001 arrived broken.")
    payments_down = replace(world, payments_url="http://127.0.0.1:9")
    payments_down.work_until_idle(settings=replace(FAST, max_attempts=2))
    assert world.status(ticket_id) == "waiting_review"
    # The money may already have moved, so the customer must not be told "refused".
    with pytest.raises(reviews.CannotReview):
        world.review(ticket_id, "rejected")
    world.review(ticket_id, "approved")
    world.work_until_idle()
    assert world.status(ticket_id) == "refunded"
    assert world.paid(1001) == [2300]
    world.assert_invariants()


def test_an_outdated_proposal_is_not_paid_but_worked_out_again(world):
    """While the ticket waited, another refund used up the shipping cost."""
    ticket_id = paused_ticket(world, 3, 'The "notebook" from order 1006 never arrived.')
    first = world.decision_id(ticket_id)
    world.open_ticket(3, 'The "gel pen set" from order 1006 arrived broken.')
    world.work_until_idle()
    assert world.paid(1006) == [2000]

    world.review(ticket_id, "approved")
    world.work_until_idle()
    assert world.status(ticket_id) == "waiting_review"
    assert world.paid(1006) == [2000]

    world.review(ticket_id, "approved")
    world.work_until_idle()
    second = world.decision_id(ticket_id)
    assert second != first
    assert world.status(ticket_id) == "waiting_review"  # A new amount needs its own approval.
    assert world.paid(1006) == [2000]

    world.review(ticket_id, "approved")
    world.work_until_idle()
    assert world.status(ticket_id) == "refunded"
    assert sorted(world.paid(1006)) == [1200, 2000]
    world.assert_invariants()


def test_two_approved_tickets_for_the_same_item(world):
    first, second = paused_ticket(world), paused_ticket(world)
    world.review(first, "approved")
    world.review(second, "approved")
    world.work_until_idle(workers=3)
    assert sorted([world.status(first), world.status(second)]) == ["refunded", "refused"]
    assert world.paid(1002) == [12000]
    world.assert_invariants()


# --- Trying again after an outage ---


class ModelIsDown(FakeModel):
    """Cannot be reached for one step."""

    def __init__(self, node):
        self.node = node

    def complete(self, node, payload, schema):
        if node == self.node:
            raise ConnectionError("the model is down")
        return super().complete(node, payload, schema)


def outage(world, node):
    down = replace(world, make_model=partial(ModelIsDown, node))
    down.work_until_idle(settings=replace(FAST, max_attempts=2))


def retry(world, ticket_id):
    with world.app.begin() as conn:
        reviews.retry(conn, ticket_id, "reviewer")


@pytest.mark.parametrize(
    ("node", "customer_id", "message", "status"),
    [
        ("intake", 1, "My mug from order 1001 arrived broken.", "refunded"),
        ("assess", 1, "My mug from order 1001 arrived broken.", "refunded"),
        ("assess", 1, HEADPHONES, "waiting_review"),
        # Decided, but the outage hit while the reply was written.
        ("notify", 2, "The jacket from order 1004 arrived broken.", "refused"),
    ],
)
def test_after_a_model_outage_the_ticket_can_be_tried_again(world, node, customer_id, message, status):
    ticket_id = world.open_ticket(customer_id, message)
    outage(world, node)
    assert world.status(ticket_id) == "waiting_review"
    with world.app.connect() as conn:
        [waiting] = reviews.waiting_reviews(conn)
    assert (waiting["allowed"], waiting["can_retry"]) == ([], True)

    retry(world, ticket_id)
    world.work_until_idle()
    assert world.status(ticket_id) == status
    assert len(world.replies(ticket_id)) == (0 if status == "waiting_review" else 1)
    assert world.paid(1001) == ([2300] if status == "refunded" else [])
    world.assert_invariants()


def test_an_outage_after_the_customers_answer(world):
    ticket_id = world.open_ticket(1, "My mug arrived broken.")
    world.work_until_idle()
    world.reply(1, ticket_id, "It is order 1001.")
    outage(world, "assess")
    # The latest decision is the old question. It is not something to approve.
    retry(world, ticket_id)
    world.work_until_idle()
    assert world.status(ticket_id) == "refunded"
    assert world.paid(1001) == [2300]
    world.assert_invariants()


def test_clicking_retry_twice_starts_one_job(world):
    ticket_id = world.open_ticket(1, "My mug from order 1001 arrived broken.")
    outage(world, "intake")
    before, barrier = jobs(world, ticket_id), Barrier(2)

    def click(_):
        barrier.wait()
        try:
            retry(world, ticket_id)
            return 1
        except reviews.CannotReview:
            return 0

    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(click, range(2))) == 1
    assert jobs(world, ticket_id) == before + 1
    world.work_until_idle()
    assert world.paid(1001) == [2300]


def test_retry_is_not_a_way_around_the_review(world):
    ticket_id = paused_ticket(world)
    with pytest.raises(reviews.CannotReview):
        retry(world, ticket_id)
    world.review(ticket_id, "rejected")
    world.work_until_idle()
    with pytest.raises(reviews.CannotReview):
        retry(world, ticket_id)
    with pytest.raises(reviews.TicketNotFound):
        retry(world, 424242)
    assert (world.status(ticket_id), world.paid(1002)) == ("refused", [])
