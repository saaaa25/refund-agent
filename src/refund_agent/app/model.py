"""Every language model call goes through `ask_model`."""

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Engine, insert

from refund_agent.app.models import ModelCall
from refund_agent.app.queue import ClaimedJob, record_event, require_lease
from refund_agent.app.rules import Reason


class Output(BaseModel):
    # Forbidding extra fields means an answer that tries to set an amount is invalid.
    model_config = ConfigDict(extra="forbid")


class Intent(Output):
    order_id: int | None = Field(ge=1, lt=2**63)
    items: list[str]  # As the customer names them.
    whole_order: bool
    opened: bool | None


class Assessment(Output):
    reason: Reason
    confidence: float = Field(ge=0, le=1)
    policy_refs: list[str]


class Reply(Output):
    text: str = Field(min_length=1)


@dataclass(frozen=True)
class ModelReply:
    text: str
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal = Decimal(0)
    model: str = ""  # As the provider reports it.


class Model(Protocol):
    name: str

    def complete(self, node: str, payload: dict, schema: type[BaseModel]) -> ModelReply: ...


T = TypeVar("T", bound=BaseModel)


def ask_model(
    engine: Engine,
    job: ClaimedJob,
    model: Model,
    node: str,
    payload: dict,
    schema: type[T],
    is_valid: Callable[[T], bool] = lambda _: True,
) -> T | None:
    """Return validated output, or None if the model was invalid twice.

    `is_valid` checks what a schema cannot, such as whether the answer matches the payload.
    """
    for _ in range(2):
        started = time.monotonic()
        reply = model.complete(node, payload, schema)
        latency_ms = round((time.monotonic() - started) * 1000)
        with engine.begin() as conn:
            require_lease(conn, job)
            conn.execute(
                insert(ModelCall).values(
                    ticket_id=job.ticket_id,
                    node=node,
                    model=reply.model or model.name,
                    input_tokens=reply.input_tokens,
                    output_tokens=reply.output_tokens,
                    latency_ms=latency_ms,
                    cost_usd=reply.cost_usd,
                )
            )
            # The same again for the ticket's timeline, which is read in order.
            record_event(
                conn,
                job.ticket_id,
                "model_call",
                node=node,
                model=reply.model or model.name,
                input_tokens=reply.input_tokens,
                output_tokens=reply.output_tokens,
                latency_ms=latency_ms,
                cost_usd=float(reply.cost_usd),
            )
        try:
            output = schema.model_validate_json(reply.text)
        except ValidationError:
            continue
        if is_valid(output):
            return output
    return None


def customer_text(conversation: list[dict]) -> str:
    return "\n".join(turn["text"] for turn in conversation if turn["from"] == "customer")


class FakeModel:
    """Keyword matching in place of a real model, so tests are free and repeatable.

    Item names must be in double quotes. The last number of 3 to 5 digits is the order.
    """

    name = "fake"

    def complete(self, node: str, payload: dict, schema: type[BaseModel]) -> ModelReply:
        answer = getattr(self, f"_{node}")(payload)
        return ModelReply(json.dumps(answer), input_tokens=0, output_tokens=0)

    def _intake(self, payload):
        said = customer_text(payload["conversation"])
        numbers = re.findall(r"\b\d{3,5}\b", said)
        opened = None
        if re.search(r"\bunopened\b|\bnot opened\b", said, re.I):
            opened = False
        elif re.search(r"\bopened\b", said, re.I):
            opened = True
        return {
            "order_id": int(numbers[-1]) if numbers else None,
            "items": re.findall(r'"([^"]+)"', said),
            "whole_order": "everything" in said.lower(),
            "opened": opened,
        }

    def _assess(self, payload):
        said = customer_text(payload["conversation"]).lower()
        for words, reason in [
            ("never arrived", "not_received"),
            ("broken", "damaged"),
            ("wrong item", "wrong_item"),
            ("changed my mind", "changed_mind"),
        ]:
            if words in said:
                return {"reason": reason, "confidence": 0.95, "policy_refs": []}
        return {"reason": "unclear", "confidence": 0.3, "policy_refs": []}

    def _notify(self, payload):
        if payload["outcome"] == "refunded":
            return {"text": f"We have refunded ${payload['amount_usd']}."}
        return {"text": f"We cannot refund this. {payload['reason']}"}
