"""The evaluation cases, and how their orders get into the two databases."""

import json
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import Engine, insert

from refund_agent.app.idempotency import refund_key
from refund_agent.app.models import Customer, Decision, Order, OrderItem, RefundIntent, Ticket
from refund_agent.payments.models import Charge, Refund, RefundedItem
from refund_agent.payments.refunds import RefundRequest

CASES_FILE = Path(__file__).with_name("cases.jsonl")


def load_cases(split: str | None = None) -> list[dict]:
    """In file order. Each case gets its own customer, so all of them can run at once."""
    cases = [json.loads(line) for line in CASES_FILE.read_text().splitlines()]
    for number, case in enumerate(cases, start=1):
        case["customer_id"] = number
        for order in case["orders"]:
            order["paid_cents"] = order["shipping_cents"] + sum(item["price_cents"] for item in order["items"])
            for position, item in enumerate(order["items"]):
                item["id"] = order["id"] * 10 + position
    return [case for case in cases if split in (None, case["split"])]


def past_refunds(case: dict) -> list[dict]:
    """Refunds made before the ticket: on the case's own orders, and on older ones made up here."""
    refunds = []
    for order in case["orders"]:
        ids = {item["name"]: item["id"] for item in order["items"]}
        for refund in order.get("refunds", []):
            refunds.append(refund | {"order_id": order["id"], "item_ids": [ids[name] for name in refund["items"]]})
    for position, days in enumerate(case["past_refunds_days_ago"]):
        order_id = 1_000_000 + case["customer_id"] * 100 + position
        refunds.append({"order_id": order_id, "item_ids": [order_id * 10], "amount_cents": 1500, "days_ago": days})
    return refunds


def load_into(app: Engine, payments: Engine, cases: list[dict], now: datetime) -> None:
    customers, orders, items, charges = [], [], [], []
    tickets, decisions, intents, refunds, refunded_items = [], [], [], [], []

    def add_order(id, customer_id, paid, shipping, days):
        delivered_at = None if days is None else now - timedelta(days=days)
        status = "shipped" if days is None else "delivered"
        orders.append(
            {"id": id, "customer_id": customer_id, "paid_cents": paid, "shipping_cents": shipping}
            | {"delivered_at": delivered_at, "status": status}
        )
        charges.append({"order_id": id, "paid_cents": paid})

    for case in cases:
        me, someone_else = case["customer_id"], case["customer_id"] + 10_000
        customers += [{"id": id, "name": f"Customer {id}", "email": f"c{id}@example.com"} for id in (me, someone_else)]
        for order in case["orders"]:
            owner = someone_else if order.get("belongs_to_someone_else") else me
            add_order(order["id"], owner, order["paid_cents"], order["shipping_cents"], order["delivered_days_ago"])
            items += [{"final_sale": False} | item | {"order_id": order["id"]} for item in order["items"]]
        known = {order["id"] for order in case["orders"]}
        for refund in past_refunds(case):
            order_id, amount, when = refund["order_id"], refund["amount_cents"], now - timedelta(days=refund["days_ago"])
            if order_id not in known:
                add_order(order_id, me, amount, 0, refund["days_ago"] + 5)
                item = {"id": order_id * 10, "order_id": order_id, "name": "Old item"}
                items.append(item | {"price_cents": amount, "final_sale": False})
            id = -len(refunds) - 1  # Never meets a generated id.
            key = refund_key(order_id, refund["item_ids"])
            request = RefundRequest(order_id=order_id, item_ids=refund["item_ids"], amount_cents=amount)
            tickets.append({"id": id, "customer_id": me, "order_id": order_id, "status": "refunded"})
            decisions.append(
                {"id": id, "ticket_id": id, "outcome": "refund", "amount_cents": amount, "item_ids": refund["item_ids"]}
                | {"policy_refs": ["2.1"], "reason": "Within policy."}
            )
            intents.append(
                {"id": id, "ticket_id": id, "order_id": order_id, "item_ids": refund["item_ids"], "amount_cents": amount}
                | {"idempotency_key": key, "status": "succeeded", "payment_ref": str(id), "created_at": when}
            )
            refunds.append(
                {"id": id, "order_id": order_id, "amount_cents": amount, "idempotency_key": key}
                | {"request_hash": request.hash(), "created_at": when}
            )
            refunded_items += [{"order_item_id": item_id, "refund_id": id} for item_id in refund["item_ids"]]

    for engine, tables in [
        (
            app,
            [(Customer, customers), (Order, orders), (OrderItem, items)]
            + [(Ticket, tickets), (Decision, decisions), (RefundIntent, intents)],
        ),
        (payments, [(Charge, charges), (Refund, refunds), (RefundedItem, refunded_items)]),
    ]:
        with engine.begin() as conn:
            for model, rows in tables:
                if rows:
                    conn.execute(insert(model), rows)
