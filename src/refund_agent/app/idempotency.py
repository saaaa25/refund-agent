import hashlib


def refund_key(order_id: int, item_ids: list[int]) -> str:
    """The same order and items always give the same key, whichever ticket or attempt asks.

    The amount is left out on purpose: asking for the same items with another amount must
    collide with the first request, not pass as a new one.
    """
    items = ",".join(str(item_id) for item_id in sorted(item_ids))
    return hashlib.sha256(f"order:{order_id};items:{items}".encode()).hexdigest()
