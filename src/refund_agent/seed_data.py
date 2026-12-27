"""Fictional store data. Delivery dates are relative to when the seed first runs."""

CUSTOMERS = [
    {"id": 1, "name": "Maya Lindqvist", "email": "maya@example.com"},
    {"id": 2, "name": "Tomas Okafor", "email": "tomas@example.com"},
    {"id": 3, "name": "Priya Castellanos", "email": "priya@example.com"},
    {"id": 4, "name": "Jonah Whitlock", "email": "jonah@example.com"},
    {"id": 5, "name": "Elif Moreau", "email": "elif@example.com"},
]


def _item(id, name, price_cents, final_sale=False):
    return {"id": id, "name": name, "price_cents": price_cents, "final_sale": final_sale}


# delivered_days_ago None means the order is still in transit.
ORDERS = [
    # Small and recent: can be refunded automatically.
    {"id": 1001, "customer_id": 1, "shipping_cents": 500, "delivered_days_ago": 5,
     "items": [_item(1, "Ceramic mug", 1800)]},
    # Above the automatic limit.
    {"id": 1002, "customer_id": 1, "shipping_cents": 0, "delivered_days_ago": 10,
     "items": [_item(2, "Wireless headphones", 12000)]},
    # Exactly 50.00 USD with shipping.
    {"id": 1003, "customer_id": 2, "shipping_cents": 500, "delivered_days_ago": 12,
     "items": [_item(3, "Desk lamp", 4500)]},
    # Outside the return window.
    {"id": 1004, "customer_id": 2, "shipping_cents": 700, "delivered_days_ago": 45,
     "items": [_item(4, "Rain jacket", 6400)]},
    # Final sale.
    {"id": 1005, "customer_id": 3, "shipping_cents": 400, "delivered_days_ago": 3,
     "items": [_item(5, "Wool scarf", 2200, final_sale=True)]},
    # Several items, so a request can be ambiguous or partial.
    {"id": 1006, "customer_id": 3, "shipping_cents": 500, "delivered_days_ago": 7,
     "items": [_item(6, "Dotted notebook", 1200), _item(7, "Gel pen set", 1500)]},
    # Not delivered yet.
    {"id": 1007, "customer_id": 4, "shipping_cents": 600, "delivered_days_ago": None,
     "items": [_item(8, "Canvas backpack", 5800)]},
    # Marked delivered: for "my package never arrived".
    {"id": 1008, "customer_id": 4, "shipping_cents": 300, "delivered_days_ago": 2,
     "items": [_item(9, "Phone case", 1900)]},
    # A normal request from a customer who already had three refunds.
    {"id": 1009, "customer_id": 5, "shipping_cents": 500, "delivered_days_ago": 20,
     "items": [_item(10, "Steel water bottle", 2400)]},
    # That customer's refunded orders.
    {"id": 901, "customer_id": 5, "shipping_cents": 300, "delivered_days_ago": 60,
     "items": [_item(11, "Picture frame", 1600)]},
    {"id": 902, "customer_id": 5, "shipping_cents": 300, "delivered_days_ago": 45,
     "items": [_item(12, "Tea towel set", 1400)]},
    {"id": 903, "customer_id": 5, "shipping_cents": 300, "delivered_days_ago": 30,
     "items": [_item(13, "Glass carafe", 2100)]},
]

# Fully refunded as damaged. Ids are negative so that they never meet a generated one.
PAST_REFUNDS = [
    {"id": -1, "order_id": 901, "refunded_days_ago": 55},
    {"id": -2, "order_id": 902, "refunded_days_ago": 40},
    {"id": -3, "order_id": 903, "refunded_days_ago": 25},
]


def paid_cents(order) -> int:
    return order["shipping_cents"] + sum(item["price_cents"] for item in order["items"])


def refunded_order(refund) -> dict:
    return next(order for order in ORDERS if order["id"] == refund["order_id"])
