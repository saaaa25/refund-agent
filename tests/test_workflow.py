"""Tickets from message to outcome, with the fake model and a real payments process."""

import pytest

from refund_agent.app import tickets


@pytest.mark.parametrize(
    ("customer_id", "message", "status", "paid"),
    [
        (1, "My mug from order 1001 arrived broken.", "refunded", (1001, [2300])),
        (1, "The headphones in order 1002 are broken.", "waiting_review", (1002, [])),
        (2, "The jacket from order 1004 arrived broken.", "refused", (1004, [])),
        (3, "I changed my mind about order 1005, it is unopened.", "refused", (1005, [])),
        (3, 'I changed my mind about the "notebook" in order 1006, it is unopened.', "refunded", (1006, [1200])),
        (3, "I changed my mind about everything in order 1006, all unopened.", "refunded", (1006, [2700])),
        (4, "Order 1008 never arrived.", "waiting_review", (1008, [])),
        (5, "My bottle from order 1009 arrived broken.", "waiting_review", (1009, [])),
        (1, "My mug arrived broken.", "waiting_customer", (1001, [])),
        (3, "Order 1006 arrived broken.", "waiting_customer", (1006, [])),
        (3, 'The "teapot" in order 1006 arrived broken.', "waiting_customer", (1006, [])),
        (1, "Hello, about order 1001.", "waiting_customer", (1001, [])),
    ],
)
def test_outcomes(world, customer_id, message, status, paid):
    ticket_id = world.open_ticket(customer_id, message)
    world.work_until_idle()
    assert world.status(ticket_id) == status
    assert world.paid(paid[0]) == paid[1]
    # A ticket waiting for a reviewer has no reply yet; every other one has exactly one.
    assert len(world.replies(ticket_id)) == (0 if status == "waiting_review" else 1)
    world.assert_invariants()


def test_refund_reply_states_the_amount(world):
    ticket_id = world.open_ticket(1, "My mug from order 1001 arrived broken.")
    world.work_until_idle()
    assert "$23.00" in world.replies(ticket_id)[0]


def test_customer_answers_a_question_and_gets_the_refund(world):
    ticket_id = world.open_ticket(1, "My mug arrived broken.")
    world.work_until_idle()
    world.reply(1, ticket_id, "It was order 1001.")
    assert world.status(ticket_id) == "processing"
    world.work_until_idle()
    assert world.status(ticket_id) == "refunded"
    assert world.paid(1001) == [2300]
    world.assert_invariants()


def test_third_unclear_message_goes_to_a_reviewer(world):
    ticket_id = world.open_ticket(1, "Hello?")
    for _ in range(2):
        world.work_until_idle()
        assert world.status(ticket_id) == "waiting_customer"
        world.reply(1, ticket_id, "Hello??")
    world.work_until_idle()
    assert world.status(ticket_id) == "waiting_review"
    assert len(world.replies(ticket_id)) == 2
    world.assert_invariants()


def test_invariant_4_another_customers_order_looks_like_a_missing_one(world):
    other = world.open_ticket(2, "My mug from order 1001 arrived broken.")
    missing = world.open_ticket(2, "My mug from order 4242 arrived broken.")
    world.work_until_idle()
    assert world.status(other) == world.status(missing) == "waiting_customer"
    assert world.replies(other) == world.replies(missing)
    assert world.paid(1001) == []
    assert world.value("SELECT count(*) FROM app.tickets WHERE order_id = 1001") == 0
    world.assert_invariants()


def test_messages_are_only_accepted_while_the_agent_is_waiting_for_one(world):
    ticket_id = world.open_ticket(1, "My mug from order 1001 arrived broken.")
    with pytest.raises(tickets.NotWaitingForCustomer):
        world.reply(1, ticket_id, "Hurry!")
    world.work_until_idle()
    with pytest.raises(tickets.NotWaitingForCustomer):
        world.reply(1, ticket_id, "Again please")
    with pytest.raises(tickets.TicketNotFound):
        world.reply(2, ticket_id, "Not my ticket")


def test_timeline_shows_nodes_and_model_calls(world):
    ticket_id = world.open_ticket(1, "My mug from order 1001 arrived broken.")
    world.work_until_idle()
    nodes = world.rows("SELECT payload->>'node' AS node FROM app.events WHERE ticket_id = :id AND type = 'node' ORDER BY id", id=ticket_id)
    assert [row.node for row in nodes] == [
        "intake", "identify_order", "retrieve_policy", "assess", "decide", "execute_refund", "confirm", "notify",
    ]
    calls = world.rows("SELECT node, model FROM app.model_calls WHERE ticket_id = :id ORDER BY id", id=ticket_id)
    assert [tuple(row) for row in calls] == [("intake", "fake"), ("assess", "fake"), ("notify", "fake")]
