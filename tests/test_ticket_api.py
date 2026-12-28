import pytest
from fastapi.testclient import TestClient

from refund_agent.app.api import app

TOKENS = {"CUSTOMER_1_TOKEN": "one", "CUSTOMER_2_TOKEN": "two", "REVIEWER_TOKEN": "rev", "CUSTOMER_3_TOKEN": ""}
MUG = "My mug from order 1001 arrived broken."


def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def client(world, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", world.app_url)
    for name, value in TOKENS.items():
        monkeypatch.setenv(name, value)
    with TestClient(app) as client:
        yield client


def open_ticket(client, message=MUG):
    response = client.post("/tickets", json={"message": message}, headers=auth("one"))
    assert response.status_code == 201
    return response.json()["id"]


def test_ticket_from_request_to_refund(client, world):
    ticket_id = open_ticket(client)
    assert client.get(f"/tickets/{ticket_id}", headers=auth("one")).json()["status"] == "processing"
    world.work_until_idle()
    ticket = client.get(f"/tickets/{ticket_id}", headers=auth("one")).json()
    assert ticket["status"] == "refunded"
    assert [message["role"] for message in ticket["messages"]] == ["customer", "agent"]


def test_reply(client, world):
    ticket_id = open_ticket(client, "My mug arrived broken.")
    early = client.post(f"/tickets/{ticket_id}/messages", json={"message": "1001"}, headers=auth("one"))
    assert early.status_code == 409
    world.work_until_idle()
    reply = client.post(f"/tickets/{ticket_id}/messages", json={"message": "Order 1001"}, headers=auth("one"))
    assert reply.status_code == 202
    world.work_until_idle()
    assert world.status(ticket_id) == "refunded"


@pytest.mark.parametrize("headers", [{}, auth("wrong"), auth(""), {"Authorization": "one"}])
def test_a_valid_token_is_required(client, headers):
    assert client.post("/tickets", json={"message": MUG}, headers=headers).status_code == 401
    assert client.get("/tickets/1", headers=headers).status_code == 401


def test_invariant_4_other_customers_tickets_look_missing(client):
    ticket_id = open_ticket(client)
    hidden = client.get(f"/tickets/{ticket_id}", headers=auth("two"))
    missing = client.get("/tickets/424242", headers=auth("two"))
    assert (hidden.status_code, hidden.json()) == (missing.status_code, missing.json())
    assert hidden.status_code == 404
    reply = client.post(f"/tickets/{ticket_id}/messages", json={"message": "x"}, headers=auth("two"))
    assert reply.status_code == 404


def test_only_the_reviewer_sees_the_timeline(client):
    ticket_id = open_ticket(client)
    assert client.get(f"/tickets/{ticket_id}/events", headers=auth("one")).status_code == 403
    assert client.get(f"/tickets/{ticket_id}/events", headers=auth("rev")).status_code == 200
    assert client.get(f"/tickets/{ticket_id}", headers=auth("rev")).status_code == 200
    assert client.post("/tickets", json={"message": MUG}, headers=auth("rev")).status_code == 403


@pytest.mark.parametrize("message", ["", "   ", "x" * 4001])
def test_message_length_is_limited(client, message):
    assert client.post("/tickets", json={"message": message}, headers=auth("one")).status_code == 422


# --- Reviews ---


@pytest.fixture
def waiting(client, world):
    ticket_id = open_ticket(client, "The headphones in order 1002 are broken.")
    world.work_until_idle()
    return ticket_id


def test_review_queue_shows_what_a_reviewer_needs(client, world, waiting):
    [item] = client.get("/reviews", headers=auth("rev")).json()
    assert item["ticket_id"] == waiting
    assert item["decision_id"] == world.decision_id(waiting)
    assert item["order_id"] == 1002
    assert item["items"] == ["Wireless headphones"]
    assert item["amount_cents"] == 12000
    assert item["policy_refs"] == ["2.1", "3.1"]
    assert item["reason"] == "The amount is above the automatic limit."
    assert item["verdict"] is None
    assert [message["content"] for message in item["messages"]] == ["The headphones in order 1002 are broken."]


def test_approve_twice_over_http(client, world, waiting):
    url = f"/reviews/{world.decision_id(waiting)}"
    answers = [client.post(url, json={"verdict": "approved"}, headers=auth("rev")) for _ in range(2)]
    assert [answer.status_code for answer in answers] == [200, 200]
    assert client.get("/reviews", headers=auth("rev")).json() == []
    world.work_until_idle()
    assert client.post(url, json={"verdict": "approved"}, headers=auth("rev")).status_code == 200
    conflict = client.post(url, json={"verdict": "rejected"}, headers=auth("rev"))
    assert conflict.status_code == 409 and "approved" in conflict.json()["detail"]
    assert world.paid(1002) == [12000]


def test_a_ticket_whose_job_failed_stays_visible_to_the_reviewer(client, world):
    """It has no decision yet, so there is nothing to approve, but it must not disappear."""
    ticket_id = open_ticket(client)
    with world.app.begin() as conn:
        conn.exec_driver_sql("UPDATE app.jobs SET attempts = 99")
    world.work_until_idle()
    [item] = client.get("/reviews", headers=auth("rev")).json()
    assert (item["ticket_id"], item["decision_id"], item["amount_cents"]) == (ticket_id, None, None)


def test_customers_cannot_review(client, world, waiting):
    url = f"/reviews/{world.decision_id(waiting)}"
    assert client.get("/reviews", headers=auth("one")).status_code == 403
    assert client.post(url, json={"verdict": "approved"}, headers=auth("one")).status_code == 403
    assert client.post(url, json={"verdict": "approved"}).status_code == 401
    assert world.status(waiting) == "waiting_review"


@pytest.mark.parametrize("body", [{}, {"verdict": "maybe"}, {"verdict": "approved", "amount_cents": 1}, {"verdict": "approved", "note": "x" * 1001}])
def test_invalid_verdicts_are_rejected(client, world, waiting, body):
    # A reviewer cannot change the amount either.
    assert client.post(f"/reviews/{world.decision_id(waiting)}", json=body, headers=auth("rev")).status_code == 422


def test_unknown_or_unreviewable_decisions(client, world):
    assert client.post("/reviews/424242", json={"verdict": "approved"}, headers=auth("rev")).status_code == 404
    ticket_id = open_ticket(client)
    world.work_until_idle()
    url = f"/reviews/{world.decision_id(ticket_id)}"
    assert client.post(url, json={"verdict": "approved"}, headers=auth("rev")).status_code == 409
