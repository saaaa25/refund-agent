# Refund operations agent

Handles a customer's refund request from message to outcome. The goal: the process can be
killed at any point and no refund is ever paid twice.

**Status:** milestone 4 of 9. Tickets go from message to outcome and survive crashes at every step.
The language model is still a keyword-matching stand-in, and reviewers cannot approve yet.

Everything runs locally with fictional data. No real payment provider is involved.

## Run it

Needs Docker (with Compose), `make` and `python3`.

```bash
make up
```

This writes random passwords and login tokens to `.env`, then starts PostgreSQL, a worker, the API on
<http://127.0.0.1:8000/docs> and the mock payments service, which is reachable only from the other
containers. Log in to the API with a token from `.env`: there is one per customer and one for the
reviewer. This is a demo login, not real authentication.

```bash
make test
```

The tests include 500 tickets handled by workers that are killed at random points.

To watch a worker die right after a payment, set a crash point from
[crash.py](src/refund_agent/app/crash.py), open a ticket, then start normally again:

```bash
CRASH_AT=after_payment_commits make up
```

`make down` stops everything. `make reset` also deletes the local database.

## Contributing

Install [uv](https://docs.astral.sh/uv/) and [gitleaks](https://github.com/gitleaks/gitleaks),
then turn on the secret-scanning hook:

```bash
uv run pre-commit install
```
