"""Writes the cases as a readable page, for checking the expected results by hand: python -m eval.listing"""

from itertools import groupby

from eval.cases import CASES_FILE, load_cases

PAGE = CASES_FILE.with_name("cases.md")


def dollars(cents: int) -> str:
    return f"${cents / 100:.2f}"


def order_line(order: dict) -> str:
    days = order["delivered_days_ago"]
    items = ", ".join(
        f"{item['name']} {dollars(item['price_cents'])}{' (final sale)' if item.get('final_sale') else ''}"
        for item in order["items"]
    )
    line = f"Order {order['id']}: {items}, shipping {dollars(order['shipping_cents'])}, "
    line += "not delivered yet" if days is None else f"delivered {days} days ago"
    for refund in order.get("refunds", []):
        line += f"; {', '.join(refund['items'])} already refunded with {dollars(refund['amount_cents'])}"
    return line + ("; **belongs to someone else**" if order.get("belongs_to_someone_else") else "")


def page() -> str:
    lines = [
        "# Evaluation cases",
        "",
        "Generated from `cases.jsonl` by `python -m eval.listing`. Do not edit this page.",
        "",
        "Each case shows the customer's message, what the database knows, and the expected outcome under",
        "[the policy](../policy/refund-policy.md). An escalation shows the amount proposed to the reviewer.",
    ]
    for category, cases in groupby(load_cases(), key=lambda case: case["category"]):
        lines += ["", f"## {category.replace('_', ' ').capitalize()}"]
        for case in cases:
            expected = case["expected"]
            amount = "" if expected["amount_cents"] is None else f" {dollars(expected['amount_cents'])}"
            lines += ["", f"**{case['id']}** → **{expected['outcome'].replace('_', ' ')}{amount}**", ""]
            lines += [f"> {line}" for line in case["message"].splitlines()] + [""]
            lines += [f"- {order_line(order)}" for order in case["orders"]]
            if case["past_refunds_days_ago"]:
                days = ", ".join(map(str, case["past_refunds_days_ago"]))
                lines.append(f"- Refunds on other orders: {days} days ago")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    PAGE.write_text(page())
