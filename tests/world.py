"""Helpers for whole-system tests, including the check that every invariant holds."""

import multiprocessing
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass

import httpx2
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text

from refund_agent.app import reviews, tickets
from refund_agent.app.model import FakeModel
from refund_agent.app.policy import policy_sections
from refund_agent.app.worker import Settings, run_worker
from refund_agent.app.workflow import setup_checkpoints

CRASH_EXIT_CODE = 137
FAST = Settings(lease_seconds=0.6, poll_seconds=0.02, backoff_seconds=0.02, max_attempts=20)


def whole_policy():
    """In place of the embedding model, which would slow down hundreds of short-lived workers."""
    return lambda _text: policy_sections()


def alembic_config(service: str, url: str) -> Config:
    config = Config("alembic.ini", ini_section=service)
    config.attributes["url"] = url
    return config


def migrated_engine(service: str, url: str):
    # Guard: these fixtures drop every table, so never point them at real data.
    assert url.endswith("/refund_test"), "tests must use the refund_test database"
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {service} CASCADE"))
        conn.execute(text(f"CREATE SCHEMA {service}"))
    command.upgrade(alembic_config(service, url), "head")
    return engine


@contextmanager
def running_payments(database_url):
    """The real payments service, in its own process."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "refund_agent.payments.api:app", "--port", str(port), "--log-level", "warning"],
        env=os.environ | {"DATABASE_URL": database_url},
    )
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            httpx2.get(f"{url}/health").raise_for_status()
            break
        except httpx2.HTTPError:
            time.sleep(0.05)
    else:
        server.kill()
        raise RuntimeError("the payments service did not start")
    try:
        yield url
    finally:
        server.terminate()
        server.wait(timeout=10)


def _worker_process(database_url, payments_url, make_model, load_policy, settings, crash_at, max_jobs):
    if crash_at:
        os.environ["CRASH_AT"] = crash_at
    run_worker(
        database_url, payments_url, make_model(), load_policy(), settings, max_jobs=max_jobs, stop_when_idle=True
    )


@dataclass
class World:
    app: Engine
    payments: Engine
    app_url: str
    payments_url: str
    # Called inside each worker process.
    make_model: Callable = FakeModel
    load_policy: Callable = whole_policy

    def open_ticket(self, customer_id: int, message: str) -> int:
        with self.app.begin() as conn:
            return tickets.create_ticket(conn, customer_id, message)

    def reply(self, customer_id: int, ticket_id: int, message: str) -> None:
        with self.app.begin() as conn:
            tickets.add_customer_message(conn, customer_id, ticket_id, message)

    def decision_id(self, ticket_id: int) -> int:
        return self.value("SELECT max(id) FROM app.decisions WHERE ticket_id = :id", id=ticket_id)

    def review(self, ticket_id: int, verdict: str, note: str | None = None) -> None:
        """Act on the ticket's latest decision."""
        with self.app.begin() as conn:
            reviews.record_verdict(conn, self.decision_id(ticket_id), "reviewer", verdict, note)

    def start_worker(self, crash_at=None, settings=FAST, max_jobs=None):
        """A separate process, forked so that hundreds of them start quickly."""
        process = multiprocessing.get_context("fork").Process(
            target=_worker_process,
            args=(self.app_url, self.payments_url, self.make_model, self.load_policy, settings, crash_at, max_jobs),
        )
        process.start()
        return process

    def work_until_idle(self, workers=1, settings=FAST, timeout=30) -> None:
        processes = [self.start_worker(settings=settings) for _ in range(workers)]
        for process in processes:
            process.join(timeout=timeout)
            assert process.exitcode == 0

    def rows(self, sql: str, engine: Engine | None = None, **params):
        with (engine or self.app).connect() as conn:
            return conn.execute(text(sql), params).all()

    def value(self, sql: str, **params):
        return self.rows(sql, **params)[0][0]

    def status(self, ticket_id: int) -> str:
        return self.value("SELECT status FROM app.tickets WHERE id = :id", id=ticket_id)

    def replies(self, ticket_id: int) -> list[str]:
        sql = "SELECT content FROM app.messages WHERE ticket_id = :id AND role = 'agent' ORDER BY id"
        return [row.content for row in self.rows(sql, id=ticket_id)]

    def event_types(self, ticket_id: int) -> list[str]:
        return [row.type for row in self.rows("SELECT type FROM app.events WHERE ticket_id = :id ORDER BY id", id=ticket_id)]

    def paid(self, order_id: int) -> list[int]:
        """Every refund the payments service really made for an order."""
        sql = "SELECT amount_cents FROM payments.refunds WHERE order_id = :id"
        return [row.amount_cents for row in self.rows(sql, self.payments, id=order_id)]

    def assert_invariants(self) -> None:
        refunds = {
            row.idempotency_key: row
            for row in self.rows("SELECT id, order_id, amount_cents, idempotency_key FROM payments.refunds", self.payments)
        }
        intents = {row.idempotency_key: row for row in self.rows("SELECT * FROM app.refund_intents")}

        # 1. Every payment belongs to one intent, and what the app calls paid was paid.
        for key, refund in refunds.items():
            intent = intents[key]
            assert (intent.order_id, intent.amount_cents) == (refund.order_id, refund.amount_cents)
            assert intent.status in ("succeeded", "pending")
        for key, intent in intents.items():
            if intent.status == "succeeded":
                assert intent.payment_ref == str(refunds[key].id)
        assert not self.rows(
            "SELECT 1 FROM unnest(ARRAY(SELECT unnest(item_ids) FROM app.refund_intents"
            " WHERE status = 'succeeded')) AS item GROUP BY item HAVING count(*) > 1"
        )

        # 2. No order is refunded beyond what was paid.
        assert not self.rows(
            "SELECT 1 FROM payments.refunds JOIN payments.charges USING (order_id)"
            " GROUP BY order_id, paid_cents HAVING sum(amount_cents) > paid_cents",
            self.payments,
        )

        # 3 and 5. Each intent matches a rules decision that allowed it, or that a reviewer approved.
        assert not self.rows(
            "SELECT 1 FROM app.refund_intents i WHERE NOT EXISTS ("
            " SELECT 1 FROM app.decisions d LEFT JOIN app.approvals a ON a.decision_id = d.id"
            " WHERE d.ticket_id = i.ticket_id AND d.amount_cents = i.amount_cents AND d.item_ids = i.item_ids"
            " AND (d.outcome = 'refund' OR (d.outcome = 'escalate' AND a.verdict = 'approved')))"
        )

        # 4. Tickets and refunds only ever touch the customer's own orders.
        assert not self.rows(
            "SELECT 1 FROM app.tickets t JOIN app.orders o ON o.id = t.order_id WHERE o.customer_id <> t.customer_id"
            " UNION ALL SELECT 1 FROM app.refund_intents i JOIN app.tickets t ON t.id = i.ticket_id"
            " JOIN app.orders o ON o.id = i.order_id WHERE o.customer_id <> t.customer_id"
        )

        # 6. No work is left over, and every ticket is finished or visibly waiting.
        assert not self.rows("SELECT 1 FROM app.jobs WHERE status IN ('queued', 'running')")
        assert not self.rows("SELECT 1 FROM app.tickets WHERE status = 'processing'")
        # A refunded ticket has a paid intent, and a paid intent has a refunded ticket.
        assert not self.rows(
            "SELECT 1 FROM app.tickets t FULL JOIN (SELECT * FROM app.refund_intents WHERE status = 'succeeded') i"
            " ON i.ticket_id = t.id WHERE (t.status = 'refunded') IS DISTINCT FROM (i.id IS NOT NULL)"
        )


@contextmanager
def open_world(app_url: str, payments_url: str):
    """An empty system on the test database, for use outside pytest."""
    app, payments = migrated_engine("app", app_url), migrated_engine("payments", payments_url)
    setup_checkpoints(app_url)
    with running_payments(payments_url) as server_url:
        yield World(app, payments, app_url, server_url)
    app.dispose()
    payments.dispose()
