import pytest
from sqlalchemy import text

from refund_agent.app import queue

MESSAGE = "My mug from order 1001 arrived broken."


def expire_leases(world):
    with world.app.begin() as conn:
        conn.execute(text("UPDATE app.jobs SET lease_until = now() - interval '1 second' WHERE status = 'running'"))


def test_a_job_is_claimed_once(world):
    world.open_ticket(1, MESSAGE)
    assert queue.claim(world.app, lease_seconds=30).attempts == 1
    assert queue.claim(world.app, lease_seconds=30) is None


def test_a_locked_job_is_skipped_instead_of_waited_for(world):
    world.open_ticket(1, MESSAGE)
    second = world.open_ticket(1, MESSAGE)
    with world.app.begin() as conn:
        conn.execute(text("SELECT 1 FROM app.jobs ORDER BY id LIMIT 1 FOR UPDATE"))
        assert queue.claim(world.app, lease_seconds=30).ticket_id == second


def test_an_expired_lease_is_taken_over_and_the_old_owner_is_shut_out(world):
    ticket_id = world.open_ticket(1, MESSAGE)
    old = queue.claim(world.app, lease_seconds=30)
    expire_leases(world)
    new = queue.claim(world.app, lease_seconds=30)
    assert (new.id, new.attempts) == (old.id, 2)
    assert "job_recovered" in world.event_types(ticket_id)

    assert queue.renew(world.app, new, 30) is True
    assert queue.renew(world.app, old, 30) is False
    with pytest.raises(queue.LeaseLost), world.app.begin() as conn:
        queue.require_lease(conn, old)
    with pytest.raises(queue.LeaseLost):
        queue.finish(world.app, old)
    queue.finish(world.app, new)
    assert queue.claim(world.app, lease_seconds=30) is None


def test_a_retry_waits_for_its_time(world):
    world.open_ticket(1, MESSAGE)
    queue.retry_later(world.app, queue.claim(world.app, 30), delay_seconds=60, error="PaymentUnknown")
    assert queue.claim(world.app, 30) is None
    with world.app.begin() as conn:
        conn.execute(text("UPDATE app.jobs SET run_after = now()"))
    assert queue.claim(world.app, 30).attempts == 2


def test_two_jobs_of_one_ticket_never_run_together(world):
    ticket_id = world.open_ticket(1, MESSAGE)
    first = queue.claim(world.app, 30)
    with world.app.begin() as conn:
        queue.enqueue(conn, ticket_id)
    assert queue.claim(world.app, 30) is None
    # Even after a crash, the first job is recovered before the second may start.
    expire_leases(world)
    recovered = queue.claim(world.app, 30)
    assert recovered.id == first.id
    queue.finish(world.app, recovered)
    assert queue.claim(world.app, 30).id != first.id
