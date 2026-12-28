"""The job queue: a PostgreSQL table with leases. All times come from the database clock."""

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, Engine, insert, text

from refund_agent.app.models import Event, Job


class LeaseLost(Exception):
    """Another worker has taken over this job. Stop, and change nothing more."""


@dataclass(frozen=True)
class ClaimedJob:
    id: int
    ticket_id: int
    attempts: int
    owner: str  # New for every claim, so an old claim can never pass for the current one.


def record_event(conn: Connection, ticket_id: int, type: str, **payload: Any) -> None:
    conn.execute(insert(Event).values(ticket_id=ticket_id, type=type, payload=payload))


def enqueue(conn: Connection, ticket_id: int) -> None:
    conn.execute(insert(Job).values(ticket_id=ticket_id, status="queued"))


CLAIM = text(
    """
    WITH next AS MATERIALIZED (
        SELECT id FROM app.jobs AS job
        WHERE (status = 'running' AND lease_until < now())
           OR (status = 'queued' AND run_after <= now() AND NOT EXISTS (
                  SELECT 1 FROM app.jobs AS other
                  WHERE other.ticket_id = job.ticket_id AND other.status = 'running'))
        ORDER BY run_after, id
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    UPDATE app.jobs SET
        status = 'running',
        attempts = attempts + 1,
        lease_owner = :owner,
        lease_until = now() + make_interval(secs => :lease_seconds)
    FROM next WHERE jobs.id = next.id
    RETURNING jobs.id, jobs.ticket_id, jobs.attempts, old.status AS old_status
    """
)


def claim(engine: Engine, lease_seconds: float) -> ClaimedJob | None:
    owner = str(uuid.uuid4())
    with engine.begin() as conn:
        row = conn.execute(CLAIM, {"owner": owner, "lease_seconds": lease_seconds}).one_or_none()
        if row is None:
            return None
        if row.old_status == "running":
            # The previous worker died or stalled: its lease ran out.
            record_event(conn, row.ticket_id, "job_recovered", job_id=row.id, attempt=row.attempts)
        return ClaimedJob(row.id, row.ticket_id, row.attempts, owner)


def require_lease(conn: Connection, job: ClaimedJob) -> None:
    """Call first in every transaction that changes something for a job.

    The row lock stops another worker from taking the job over until the transaction ends.
    """
    held = conn.scalar(
        text("SELECT 1 FROM app.jobs WHERE id = :id AND lease_owner = :owner AND status = 'running' FOR UPDATE"),
        {"id": job.id, "owner": job.owner},
    )
    if not held:
        raise LeaseLost


def renew(engine: Engine, job: ClaimedJob, lease_seconds: float) -> bool:
    with engine.begin() as conn:
        renewed = conn.execute(
            text(
                "UPDATE app.jobs SET lease_until = now() + make_interval(secs => :lease_seconds)"
                " WHERE id = :id AND lease_owner = :owner AND status = 'running'"
            ),
            {"id": job.id, "owner": job.owner, "lease_seconds": lease_seconds},
        )
        return renewed.rowcount == 1


def finish(engine: Engine, job: ClaimedJob) -> None:
    with engine.begin() as conn:
        require_lease(conn, job)
        conn.execute(text("UPDATE app.jobs SET status = 'done' WHERE id = :id"), {"id": job.id})
        record_event(conn, job.ticket_id, "job_done", job_id=job.id)


def retry_later(engine: Engine, job: ClaimedJob, delay_seconds: float, error: str) -> None:
    with engine.begin() as conn:
        require_lease(conn, job)
        conn.execute(
            text(
                "UPDATE app.jobs SET status = 'queued', run_after = now() + make_interval(secs => :delay)"
                " WHERE id = :id"
            ),
            {"id": job.id, "delay": delay_seconds},
        )
        record_event(
            conn, job.ticket_id, "job_retry_scheduled", job_id=job.id, attempt=job.attempts, error=error, delay=delay_seconds
        )


def give_up(engine: Engine, job: ClaimedJob) -> None:
    """Too many attempts: hand the ticket to a reviewer instead of losing it."""
    with engine.begin() as conn:
        require_lease(conn, job)
        conn.execute(text("UPDATE app.jobs SET status = 'failed' WHERE id = :id"), {"id": job.id})
        # Leave the ticket alone if it already has an outcome, or a newer job to work on it.
        conn.execute(
            text(
                "UPDATE app.tickets SET status = 'waiting_review', updated_at = now()"
                " WHERE id = :id AND status = 'processing' AND NOT EXISTS ("
                "SELECT 1 FROM app.jobs WHERE ticket_id = :id AND status = 'queued')"
            ),
            {"id": job.ticket_id},
        )
        record_event(conn, job.ticket_id, "job_gave_up", job_id=job.id, attempts=job.attempts - 1)


def has_unfinished(engine: Engine) -> bool:
    with engine.connect() as conn:
        return conn.scalar(text("SELECT EXISTS (SELECT 1 FROM app.jobs WHERE status IN ('queued', 'running'))"))
