"""The rules engine: plain code that sets every outcome and amount. No model, no database."""

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, get_args

import yaml
from pydantic import BaseModel, ConfigDict, Field

from refund_agent.clock import Clock

RULES_FILE = Path(__file__).parents[3] / "policy/rules.yaml"

Reason = Literal["damaged", "wrong_item", "changed_mind", "not_received", "unclear"]
# Told to the customer when nothing they asked for can be refunded.
BLOCKED = {
    "2.3": "Final sale items are only refunded if they arrived damaged or were the wrong item.",
    "2.4": "This was already refunded.",
}
Outcome = Literal["refund", "refuse", "ask_customer", "escalate"]


class Rules(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    return_window_days: int = Field(ge=0)
    automatic_refund_limit_cents: int = Field(ge=0)
    repeat_refund_count: int = Field(ge=1)
    repeat_refund_days: int = Field(ge=0)
    min_confidence: float = Field(ge=0, le=1)
    max_questions: int = Field(ge=0)


def load_rules(path: Path = RULES_FILE) -> Rules:
    return Rules.model_validate(yaml.safe_load(path.read_text()))


@dataclass(frozen=True)
class Claim:
    """What the customer says, as the model understood it."""

    reason: Reason
    item_ids: tuple[int, ...]
    confidence: float
    opened: bool | None = None  # None: the customer did not say.

    def __post_init__(self):
        if self.reason not in get_args(Reason):
            raise ValueError(f"unknown reason: {self.reason}")


@dataclass(frozen=True)
class Item:
    id: int
    price_cents: int
    final_sale: bool = False
    name: str = ""


@dataclass(frozen=True)
class OrderFacts:
    """What the database says."""

    order_id: int
    paid_cents: int
    shipping_cents: int
    delivered_at: datetime | None
    items: tuple[Item, ...]
    refunded_item_ids: frozenset[int] = frozenset()
    refunded_cents: int = 0
    customer_refund_dates: tuple[datetime, ...] = ()  # Across all of the customer's orders.


@dataclass(frozen=True)
class RuleDecision:
    outcome: Outcome
    policy_refs: tuple[str, ...]
    reason: str
    # For an escalation, the amount and items proposed to the reviewer, if policy supports any.
    amount_cents: int | None = None
    item_ids: tuple[int, ...] = ()


def decide(claim: Claim, order: OrderFacts | None, rules: Rules, clock: Clock, questions_asked: int = 0) -> RuleDecision:
    def days_since(moment: datetime) -> int:
        return (clock.now().astimezone(UTC).date() - moment.astimezone(UTC).date()).days

    decision = _apply_policy(claim, order, rules, days_since)

    if decision.outcome == "ask_customer":
        if questions_asked < rules.max_questions:
            return decision
        return RuleDecision("escalate", decision.policy_refs, f"Still unclear after {questions_asked} questions. {decision.reason}")

    recent = sum(days_since(date) <= rules.repeat_refund_days for date in order.customer_refund_dates)
    if recent >= rules.repeat_refund_count:
        return RuleDecision(
            "escalate",
            (*decision.policy_refs, "3.3"),
            f"The customer had {recent} refunds in {rules.repeat_refund_days} days. {decision.reason}",
            decision.amount_cents,
            decision.item_ids,
        )
    return decision


def _apply_policy(claim: Claim, order: OrderFacts | None, rules: Rules, days_since) -> RuleDecision:
    """Everything except the question limit and the customer's refund history.

    For ask_customer, the reason is the question itself.
    """
    if order is None:
        return RuleDecision("ask_customer", ("3.5",), "Which order is this about? Please send the order number.")

    items_by_id = {item.id: item for item in order.items}
    requested = [items_by_id.get(item_id) for item_id in dict.fromkeys(claim.item_ids)]

    # Written as "not >=" so that a NaN confidence counts as low.
    if not claim.confidence >= rules.min_confidence or claim.reason == "unclear":
        return RuleDecision("ask_customer", ("3.5",), "What is wrong with the item, or why would you like a refund?")
    if not requested or None in requested:
        return RuleDecision("ask_customer", ("3.5",), "Which item or items in the order is this about?")

    if order.delivered_at is None:
        return RuleDecision("escalate", ("3.4",), "The order has not been delivered.")

    missing_package = claim.reason == "not_received"
    if not missing_package:
        days = days_since(order.delivered_at)
        if days > rules.return_window_days:
            return RuleDecision("refuse", ("1.1",), f"Delivered {days} days ago, outside the return window.")

    changed_mind = claim.reason == "changed_mind"
    blocked_refs = {}
    for item in requested:
        if item.id in order.refunded_item_ids:
            blocked_refs[item.id] = "2.4"
        elif changed_mind and item.final_sale:
            blocked_refs[item.id] = "2.3"
    eligible = [item for item in requested if item.id not in blocked_refs]

    amount = sum(item.price_cents for item in eligible)
    if not changed_mind:
        amount += order.shipping_cents
    # Shipping may have gone out with an earlier refund: never exceed what is left.
    amount = min(amount, order.paid_cents - order.refunded_cents)
    item_ids = tuple(item.id for item in eligible)
    if not eligible or amount <= 0:
        amount, item_ids = None, ()

    if missing_package:
        return RuleDecision("escalate", ("3.2",), "Marked delivered, but the customer says it never arrived.", amount, item_ids)

    if amount is None:
        refs = tuple(sorted(set(blocked_refs.values()))) or ("2.4",)
        return RuleDecision("refuse", refs, " ".join(BLOCKED[ref] for ref in refs))

    if changed_mind and claim.opened is None:
        return RuleDecision("ask_customer", ("2.2", "3.5"), "Is the item still unopened?")
    if changed_mind and claim.opened:
        return RuleDecision("refuse", ("2.2",), "Opened items cannot be returned for a change of mind.")

    refs = ("2.2",) if changed_mind else ("2.1",)
    if blocked_refs:
        refs = (*refs, *sorted(set(blocked_refs.values())), "3.6")
        return RuleDecision("escalate", refs, "Only some of the requested items can be refunded.", amount, item_ids)
    if amount > rules.automatic_refund_limit_cents:
        return RuleDecision("escalate", (*refs, "3.1"), "The amount is above the automatic limit.", amount, item_ids)
    return RuleDecision("refund", refs, "Within policy.", amount, item_ids)
