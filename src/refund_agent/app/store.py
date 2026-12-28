from sqlalchemy import Connection, select

from refund_agent.app.models import Order, OrderItem, RefundIntent
from refund_agent.app.rules import Item, OrderFacts


def order_facts(conn: Connection, customer_id: int, order_id: int) -> OrderFacts | None:
    """The facts the rules need, or None if this customer has no such order.

    "Not yours" and "does not exist" look the same on purpose.
    """
    order = conn.execute(
        select(Order.__table__).where(Order.id == order_id, Order.customer_id == customer_id)
    ).one_or_none()
    if order is None:
        return None

    items = conn.execute(
        select(OrderItem.id, OrderItem.name, OrderItem.price_cents, OrderItem.final_sale)
        .where(OrderItem.order_id == order_id)
        .order_by(OrderItem.id)
    )
    # A pending refund may already have been paid, so only a failed one is ignored.
    refunds = conn.execute(
        select(RefundIntent.order_id, RefundIntent.item_ids, RefundIntent.amount_cents, RefundIntent.created_at)
        .join(Order, Order.id == RefundIntent.order_id)
        .where(Order.customer_id == customer_id, RefundIntent.status != "failed")
        .order_by(RefundIntent.created_at)
    ).all()
    of_this_order = [refund for refund in refunds if refund.order_id == order_id]

    return OrderFacts(
        order_id=order.id,
        paid_cents=order.paid_cents,
        shipping_cents=order.shipping_cents,
        delivered_at=order.delivered_at,
        items=tuple(Item(**item._mapping) for item in items),
        refunded_item_ids=frozenset(item_id for refund in of_this_order for item_id in refund.item_ids),
        refunded_cents=sum(refund.amount_cents for refund in of_this_order),
        customer_refund_dates=tuple(refund.created_at for refund in refunds),
    )


def match_items(order: OrderFacts, names: list[str], whole_order: bool) -> list[int]:
    """Turn the customer's words into item ids. An empty list means "ask which item"."""
    if whole_order or (not names and len(order.items) == 1):
        return [item.id for item in order.items]
    item_ids = []
    for name in (name.strip().lower() for name in names):
        matches = [item.id for item in order.items if name and (name in item.name.lower() or item.name.lower() in name)]
        if len(matches) != 1:
            return []  # Unknown or ambiguous: never guess.
        item_ids += matches
    return item_ids
