"""500 tickets, several workers, a random crash point for most of the runs, and a busy reviewer."""

import random
import time
from collections import Counter

from sqlalchemy import insert

from refund_agent.app.crash import CRASH_POINTS
from refund_agent.app.models import Customer, Order, OrderItem
from refund_agent.payments.models import Charge
from world import CRASH_EXIT_CODE

TICKETS = 500
WORKERS = 8
SEED = 20260131


def add_orders(world, count):
    """Orders of one 10.00 USD item. One in five is over the automatic limit.

    Each has its own customer: otherwise the repeated refunds rule would stop nearly all payments.
    """
    customers, orders, items = [], [], []
    for n in range(count):
        id, price = 5000 + n, 9000 if n % 5 == 0 else 1000
        customers.append({"id": id, "name": f"Customer {id}", "email": f"customer{id}@example.com"})
        orders.append(
            {"id": id, "customer_id": id, "paid_cents": price + 500, "shipping_cents": 500, "status": "delivered"}
        )
        items.append({"id": id, "order_id": id, "name": f"Item {id}", "price_cents": price, "final_sale": False})
    with world.app.begin() as conn:
        delivered_at = conn.exec_driver_sql("SELECT now() - interval '3 days'").scalar()
        conn.execute(insert(Customer), customers)
        conn.execute(insert(Order), [order | {"delivered_at": delivered_at} for order in orders])
        conn.execute(insert(OrderItem), items)
    with world.payments.begin() as conn:
        conn.execute(insert(Charge), [{"order_id": o["id"], "paid_cents": o["paid_cents"]} for o in orders])
    return orders


def review_waiting_tickets(world, rng):
    """Approve three in four, and often click twice. Returns how many tickets got their first verdict."""
    waiting = world.rows(
        "SELECT t.id FROM app.tickets t WHERE t.status = 'waiting_review' AND NOT EXISTS ("
        " SELECT 1 FROM app.decisions d JOIN app.approvals a ON a.decision_id = d.id WHERE d.ticket_id = t.id)"
        " AND (SELECT amount_cents FROM app.decisions d WHERE d.ticket_id = t.id ORDER BY id DESC LIMIT 1) IS NOT NULL"
        " ORDER BY t.id"
    )
    for row in waiting:
        verdict = "approved" if rng.random() < 0.75 else "rejected"
        for _ in range(rng.choice([1, 2])):
            world.review(row.id, verdict)
    return len(waiting)


def test_500_tickets_with_random_crashes(world):
    rng = random.Random(SEED)
    # Fewer orders than tickets, so many tickets compete for the same item.
    orders = add_orders(world, 350)
    for n in range(TICKETS):
        order = orders[n] if n < len(orders) else rng.choice(orders)
        problem = rng.choice(["arrived broken", "arrived broken", "arrived broken", "is fine, hello"])
        world.open_ticket(order["customer_id"], f"Order {order['id']} {problem}.")

    # Every worker process takes one job and has an 80% chance of being told to die on the way.
    exits, running, deadline = Counter(), [], time.monotonic() + 240
    unfinished = "SELECT count(*) FROM app.jobs WHERE status IN ('queued', 'running')"
    reviewed = 0
    while world.value(unfinished) or running:
        reviewed += review_waiting_tickets(world, rng)
        assert time.monotonic() < deadline, "the queue did not drain"
        for process in [process for process in running if not process.is_alive()]:
            exits[process.exitcode] += 1
            running.remove(process)
        while len(running) < WORKERS:
            crash_at = rng.choice(CRASH_POINTS) if rng.random() < 0.8 else None
            running.append(world.start_worker(crash_at=crash_at, max_jobs=1))
        if not world.value(unfinished):
            for process in running:
                process.join(timeout=30)
                exits[process.exitcode] += 1
            running = []
        time.sleep(0.01)

    statuses = Counter(row.status for row in world.rows("SELECT status FROM app.tickets WHERE id > 0"))
    print(f"\nseed {SEED}: {TICKETS} tickets, {exits[CRASH_EXIT_CODE]} crashes, {reviewed} reviews, outcomes {dict(statuses)}")
    assert set(exits) == {0, CRASH_EXIT_CODE}, "a worker failed in an unplanned way"
    assert exits[CRASH_EXIT_CODE] >= 300, "too few crashes to mean anything"
    assert statuses["refunded"] >= 150, "too few payments to mean anything"
    approved = world.value(
        "SELECT count(*) FROM app.approvals a JOIN app.decisions d ON d.id = a.decision_id"
        " JOIN app.tickets t ON t.id = d.ticket_id WHERE a.verdict = 'approved' AND t.status = 'refunded' AND t.id > 0"
    )
    assert approved >= 40, "too few approved payments to mean anything"
    assert sum(statuses.values()) == TICKETS
    assert world.value("SELECT count(*) FROM app.refund_intents WHERE status = 'pending'") == 0
    # One decision per job and at most one reply per job, however often it was restarted.
    assert world.value("SELECT count(*) FROM app.decisions WHERE job_id IS NOT NULL") == TICKETS
    world.assert_invariants()
