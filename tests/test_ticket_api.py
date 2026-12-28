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
