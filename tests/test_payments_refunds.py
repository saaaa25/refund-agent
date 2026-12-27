"""POST /refunds: a retry never pays twice, and an order is never over-refunded."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, insert, select, text

from refund_agent.payments.api import app
from refund_agent.payments.models import Charge, Refund, RefundedItem
from refund_agent.payments.refunds import RefundRejected, RefundRequest, execute_refund

ORDER = {"order_id": 1, "item_ids": [1], "amount_cents": 600}


@pytest.fixture
def engine(payments_engine):
    """Two orders of 10.00 USD. These tests commit, so they clean up after themselves."""
    with payments_engine.begin() as conn:
        conn.execute(insert(Charge), [{"order_id": 1, "paid_cents": 1000}, {"order_id": 2, "paid_cents": 1000}])
    yield payments_engine
    with payments_engine.begin() as conn:
        conn.execute(text("TRUNCATE payments.charges, payments.refunds, payments.refunded_items"))


@pytest.fixture
def client(engine, payments_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", payments_url)
    with TestClient(app) as client:
        yield client


def post(client, key="key-1", **changes):
    return client.post("/refunds", json=ORDER | changes, headers={"Idempotency-Key": key})


def paid_out(engine, order_id=1):
    """(number of refunds, total cents) actually recorded for an order."""
    with engine.connect() as conn:
        return tuple(
            conn.execute(
                select(func.count(), func.coalesce(func.sum(Refund.amount_cents), 0)).where(
                    Refund.order_id == order_id
                )
            ).one()
        )


def assert_rejected(response, status, code):
    assert response.status_code == status
    assert response.json()["detail"]["code"] == code


def test_refund_is_paid_and_recorded(client, engine):
    response = post(client)
    assert response.status_code == 200
    assert response.json()["amount_cents"] == 600
    assert paid_out(engine) == (1, 600)
    with engine.connect() as conn:
        assert conn.execute(select(RefundedItem.order_item_id)).scalars().all() == [1]


def test_invariant_1_replay_returns_the_original_result_and_pays_nothing(client, engine):
    first = post(client)
    replay = post(client)
    assert replay.status_code == 200
    assert replay.json() == first.json()
    assert paid_out(engine) == (1, 600)


def test_item_order_does_not_make_a_different_request(client, engine):
    first = post(client, item_ids=[1, 2])
    assert post(client, item_ids=[2, 1]).json() == first.json()
    assert paid_out(engine) == (1, 600)


@pytest.mark.parametrize("change", [{"amount_cents": 601}, {"item_ids": [2]}, {"order_id": 2}, {"order_id": 99}])
def test_same_key_with_a_different_request_is_a_conflict(client, engine, change):
    post(client)
    assert_rejected(post(client, **change), 409, "idempotency_key_reused")
    assert paid_out(engine) == (1, 600)
    assert paid_out(engine, order_id=2) == (0, 0)


def test_invariant_1_item_cannot_be_refunded_under_another_key(client, engine):
    post(client, amount_cents=100)
    assert_rejected(post(client, key="key-2", amount_cents=100), 409, "item_already_refunded")
    # A partly refunded set is rejected whole: item 2 must stay refundable.
    assert_rejected(post(client, key="key-3", item_ids=[1, 2], amount_cents=100), 409, "item_already_refunded")
    assert paid_out(engine) == (1, 100)
    assert post(client, key="key-4", item_ids=[2], amount_cents=100).status_code == 200


def test_invariant_2_total_never_exceeds_the_amount_paid(client, engine):
    post(client)
    assert_rejected(post(client, key="key-2", item_ids=[2], amount_cents=401), 409, "exceeds_amount_paid")
    assert paid_out(engine) == (1, 600)
    # The rejected attempt left nothing behind, so the exact remainder still goes through.
    assert post(client, key="key-2", item_ids=[2], amount_cents=400).status_code == 200
    assert paid_out(engine) == (2, 1000)


def test_unknown_order(client):
    assert_rejected(post(client, order_id=99), 404, "unknown_order")


@pytest.mark.parametrize(
    "change",
    [
        {"amount_cents": 0},
        {"amount_cents": -5},
        {"amount_cents": 1.5},
        {"amount_cents": "600"},
        {"amount_cents": 2**63},
        {"item_ids": []},
        {"item_ids": [1, 1]},
        {"note": "unexpected"},
    ],
)
def test_invalid_request_is_rejected(client, engine, change):
    assert post(client, **change).status_code == 422
    assert paid_out(engine) == (0, 0)


@pytest.mark.parametrize("headers", [{}, {"Idempotency-Key": ""}, {"Idempotency-Key": "x" * 256}])
def test_a_usable_key_is_required(client, engine, headers):
    assert client.post("/refunds", json=ORDER, headers=headers).status_code == 422
    assert paid_out(engine) == (0, 0)


def run_together(engine, attempts):
    """Run every (key, request) at the same moment; return each result or rejection code."""
    barrier = Barrier(len(attempts))

    def attempt(key, request):
        with engine.connect() as conn:
            conn.execute(select(1))  # Connect first, so the threads really start together.
            conn.rollback()
            barrier.wait(timeout=10)
            try:
                with conn.begin():
                    return execute_refund(conn, key, RefundRequest(**request)).id
            except RefundRejected as error:
                return error.code

    with ThreadPoolExecutor(len(attempts)) as pool:
        return list(pool.map(lambda args: attempt(*args), attempts))


ROUNDS = range(20)


@pytest.mark.parametrize("_", ROUNDS)
def test_concurrent_retries_pay_once(engine, _):
    results = run_together(engine, [("same", ORDER)] * 8)
    assert len(set(results)) == 1 and isinstance(results[0], int)
    assert paid_out(engine) == (1, 600)


@pytest.mark.parametrize("_", ROUNDS)
def test_concurrent_refunds_of_one_item_pay_once(engine, _):
    results = run_together(engine, [(f"key-{n}", ORDER | {"amount_cents": 100}) for n in range(8)])
    assert results.count("item_already_refunded") == 7
    assert paid_out(engine) == (1, 100)


@pytest.mark.parametrize("_", ROUNDS)
def test_concurrent_refunds_of_different_items_stay_within_the_amount_paid(engine, _):
    attempts = [(f"key-{n}", {"order_id": 1, "item_ids": [n], "amount_cents": 300}) for n in range(1, 9)]
    results = run_together(engine, attempts)
    assert results.count("exceeds_amount_paid") == 5
    assert paid_out(engine) == (3, 900)


@pytest.mark.parametrize("_", ROUNDS)
def test_concurrent_use_of_one_key_for_two_orders_pays_once(engine, _):
    # The two requests lock different charge rows, so only the unique key separates them.
    results = run_together(engine, [("same", ORDER), ("same", ORDER | {"order_id": 2, "item_ids": [2]})])
    assert results.count("idempotency_key_reused") == 1
    assert paid_out(engine)[0] + paid_out(engine, order_id=2)[0] == 1
