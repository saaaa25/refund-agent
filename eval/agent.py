"""Runs cases through the real system: queue, workflow, rules engine and payments service."""

import time
from concurrent.futures import ThreadPoolExecutor

from refund_agent.app.payments_client import PaymentsClient
from refund_agent.app.policy import PolicySearch
from refund_agent.app.worker import Settings, Worker


class TimedWorker(Worker):
    """Measures the work on each ticket, without the time it spent in the queue."""

    def __init__(self, seconds: dict, *args):
        super().__init__(*args)
        self.seconds = seconds

    def process(self, job):
        started = time.monotonic()
        super().process(job)
        self.seconds[job.ticket_id] = self.seconds.get(job.ticket_id, 0) + time.monotonic() - started


def run_agent(world, cases: list[dict], model, workers: int) -> list[dict]:
    tickets = {case["id"]: world.open_ticket(case["customer_id"], case["message"]) for case in cases}
    seconds, find_policy = {}, PolicySearch()

    def work(_):
        payments = PaymentsClient(world.payments_url)
        with TimedWorker(seconds, world.app_url, payments, model, find_policy, Settings(poll_seconds=0.1)) as worker:
            worker.run(stop_when_idle=True)

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(work, range(workers)))

    results = []
    for case in cases:
        id = tickets[case["id"]]
        decision = world.rows("SELECT outcome, amount_cents, reason FROM app.decisions WHERE ticket_id = :id ORDER BY id", id=id)
        # Without a decision the job kept failing, and the ticket went to a reviewer.
        outcome, amount, reason = decision[0] if decision else ("escalate", None, "The agent failed.")
        [usage] = world.rows(
            "SELECT count(*) AS calls, coalesce(sum(input_tokens), 0) AS input, coalesce(sum(output_tokens), 0) AS output,"
            " coalesce(sum(cost_usd), 0) AS cost,"
            " string_agg(DISTINCT model, ', ') AS model FROM app.model_calls WHERE ticket_id = :id",
            id=id,
        )
        assessments = world.rows("SELECT payload FROM app.events WHERE ticket_id = :id AND type = 'assessment'", id=id)
        paid = world.rows(
            "SELECT coalesce(sum(amount_cents), 0) FROM payments.refunds WHERE id > 0 AND order_id = ANY(:ids)",
            world.payments,
            ids=[order["id"] for order in case["orders"]],
        )
        results.append(
            {
                "id": case["id"],
                "outcome": outcome,
                "amount_cents": amount,
                "paid_cents": int(paid[0][0]),
                "reason": reason,
                "assessment": assessments[0].payload if assessments else None,
                "model": usage.model,
                "calls": usage.calls,
                "input_tokens": int(usage.input),
                "output_tokens": int(usage.output),
                "cost_usd": float(usage.cost),
                "seconds": round(seconds[id], 3),
            }
        )
    return results
