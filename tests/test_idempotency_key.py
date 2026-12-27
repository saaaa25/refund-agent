from refund_agent.app.idempotency import refund_key


def test_key_is_stable_and_ignores_item_order():
    assert refund_key(1001, [2, 1]) == refund_key(1001, [1, 2])
    # Pinned: changing the format would let an in-flight refund be sent under a new key.
    assert refund_key(1001, [1, 2]) == "a49e629e97bcab25f65c20a21f264e07601100117b8a636fb41a2b429cf58e98"


def test_key_differs_by_order_and_items():
    keys = {refund_key(1, [1]), refund_key(2, [1]), refund_key(1, [2]), refund_key(1, [1, 2]), refund_key(1, [12]), refund_key(11, [2])}
    assert len(keys) == 6
