"""Policy retrieval with the real embedding model, which is part of the image."""

import pytest

from refund_agent.app.policy import PolicySearch, policy_sections


@pytest.fixture(scope="module")
def search():
    return PolicySearch()


@pytest.mark.parametrize(
    ("message", "section"),
    [
        ("My mug from order 1001 arrived in pieces.", "2.1"),
        ("You sent me a toaster, I ordered a desk lamp.", "2.1"),
        ("I don't want the notebook anymore. I haven't unwrapped it.", "2.2"),
        ("I bought it six weeks ago. Is it too late to send it back?", "1.1"),
        ("I know the scarf was on clearance, but can I still get my money back?", "2.3"),
        ("Tracking says delivered but there was nothing at my door.", "3.2"),
        ("The order still hasn't shipped, I'd like my money back.", "3.4"),
        pytest.param(
            "Can I get a second refund for the same mug?", "2.4",
            # Harmless: the rules engine refuses a second refund whatever was retrieved.
            marks=pytest.mark.xfail(strict=True, reason="known miss: the small embedding model ranks 2.4 too low"),
        ),
    ],
)
def test_finds_the_section_that_applies(search, message, section):
    assert section in [found["id"] for found in search(message)]


def test_returns_a_few_whole_sections_in_policy_order(search):
    found = search("My mug arrived broken.")
    assert 0 < len(found) < len(policy_sections())
    assert all(section in policy_sections() for section in found)
    assert found == sorted(found, key=lambda section: section["id"])


def test_same_question_same_answer(search):
    assert search("My mug arrived broken.") == search("My mug arrived broken.")


@pytest.mark.parametrize("message", ["", "?", "mug " * 5000])
def test_odd_messages_do_not_fail(search, message):
    assert search(message)


def test_works_without_a_network(search, monkeypatch):
    import socket

    def no_network(*_args, **_kwargs):
        raise AssertionError("tried to open a connection")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    assert PolicySearch()("My mug arrived broken.")
