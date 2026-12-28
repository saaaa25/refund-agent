import logging
import os
import threading
import time
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass

from refund_agent.app import queue
from refund_agent.app.claude import DEFAULT_MODEL, PRICES, ClaudeModel
from refund_agent.app.crash import CRASH_POINTS, crash_point
from refund_agent.app.model import FakeModel, Model
from refund_agent.app.payments_client import PaymentsClient
from refund_agent.app.policy import PolicySearch
from refund_agent.app.rules import load_rules
from refund_agent.app.workflow import Context, build_graph, open_checkpointer, run_workflow
from refund_agent.clock import Clock
from refund_agent.db import open_engine

log = logging.getLogger("worker")


@dataclass(frozen=True)
class Settings:
    lease_seconds: float = 30
    poll_seconds: float = 0.5
    max_attempts: int = 6  # Counts crashes as well as errors.
    backoff_seconds: float = 1
    max_backoff_seconds: float = 60

    def backoff(self, attempts: int) -> float:
        return min(self.backoff_seconds * 2 ** (attempts - 1), self.max_backoff_seconds)


class Worker:
    def __init__(self, database_url: str, payments: PaymentsClient, model: Model, find_policy, settings: Settings):
        self.engine = open_engine(database_url)
        self.payments = payments
        self.model = model
        self.find_policy = find_policy
        self.settings = settings
        self.rules = load_rules()
        self.clock = Clock()
        self.checkpointer = open_checkpointer(database_url)
        self.graph = build_graph(self.checkpointer)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.checkpointer.conn.close()
        self.engine.dispose()

    def run(self, max_jobs: int | None = None, stop_when_idle: bool = False) -> None:
        taken = 0
        while max_jobs is None or taken < max_jobs:
            job = queue.claim(self.engine, self.settings.lease_seconds)
            if job:
                self.process(job)
                taken += 1
            elif stop_when_idle and not queue.has_unfinished(self.engine):
                return
            else:
                time.sleep(self.settings.poll_seconds)

    def process(self, job: queue.ClaimedJob) -> None:
        try:
            if job.attempts > self.settings.max_attempts:
                queue.give_up(self.engine, job)
                return
            try:
                with self._heartbeat(job):
                    self.run_graph(job)
            except queue.LeaseLost:
                raise
            except Exception as error:
                log.exception("job %s, attempt %s failed", job.id, job.attempts)
                delay = self.settings.backoff(job.attempts)
                queue.retry_later(self.engine, job, delay, error=type(error).__name__)
                return
            crash_point("before_job_done")
            queue.finish(self.engine, job)
        except queue.LeaseLost:
            log.warning("job %s was taken over by another worker", job.id)

    def run_graph(self, job: queue.ClaimedJob) -> None:
        run_workflow(self.graph, self.context(job))

    def context(self, job: queue.ClaimedJob) -> Context:
        return Context(self.engine, self.model, self.find_policy, self.payments, self.rules, self.clock, job)

    @contextmanager
    def _heartbeat(self, job: queue.ClaimedJob):
        """Renew the lease in the background, so only a dead or frozen worker loses it."""
        stop = threading.Event()

        def beat():
            while not stop.wait(self.settings.lease_seconds / 3):
                try:
                    if not queue.renew(self.engine, job, self.settings.lease_seconds):
                        return
                except Exception:
                    log.exception("could not renew the lease of job %s", job.id)

        thread = threading.Thread(target=beat, daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()


def model_from_env(env: Mapping[str, str]) -> Model:
    provider = env.get("MODEL_PROVIDER") or "fake"
    if provider == "fake":
        return FakeModel()
    if provider != "anthropic":
        raise SystemExit("MODEL_PROVIDER must be fake or anthropic")
    name = env.get("MODEL_NAME") or DEFAULT_MODEL
    if name not in PRICES:
        raise SystemExit(f"MODEL_NAME must be one of: {', '.join(PRICES)}")
    if not env.get("ANTHROPIC_API_KEY"):
        raise SystemExit("MODEL_PROVIDER is anthropic, but ANTHROPIC_API_KEY is empty. Add it to .env.")
    return ClaudeModel(name, env["ANTHROPIC_API_KEY"])


def run_worker(database_url: str, payments_url: str, model: Model, find_policy, settings: Settings, **limits) -> None:
    crash_at = os.environ.get("CRASH_AT")
    if crash_at and crash_at not in CRASH_POINTS:
        raise SystemExit(f"CRASH_AT must be one of: {', '.join(CRASH_POINTS)}")
    with Worker(database_url, PaymentsClient(payments_url), model, find_policy, settings) as worker:
        worker.run(**limits)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    model = model_from_env(os.environ)
    log.info("using model: %s", model.name)
    run_worker(os.environ["DATABASE_URL"], os.environ["PAYMENTS_URL"], model, PolicySearch(), Settings())
