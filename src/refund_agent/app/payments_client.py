import httpx2


class PaymentUnknown(Exception):
    """No clear answer: the money may or may not have moved. Ask again with the same key."""


class PaymentRejected(Exception):
    """A definite no: nothing was paid."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class PaymentsClient:
    def __init__(self, base_url: str, timeout_seconds: float = 5):
        self._client = httpx2.Client(base_url=base_url, timeout=timeout_seconds)

    def refund(self, key: str, order_id: int, item_ids: list[int], amount_cents: int) -> str:
        """Return the payment reference."""
        try:
            response = self._post(key, {"order_id": order_id, "item_ids": item_ids, "amount_cents": amount_cents})
            if response.status_code in (404, 409):
                raise PaymentRejected(response.json()["detail"]["code"])
            response.raise_for_status()
            return str(response.json()["id"])
        except (httpx2.HTTPError, ValueError, KeyError, TypeError) as error:
            # Includes server errors and garbled answers: none of them says "not paid".
            raise PaymentUnknown(type(error).__name__) from error

    def _post(self, key: str, body: dict) -> httpx2.Response:
        return self._client.post("/refunds", json=body, headers={"Idempotency-Key": key})
