# Refund operations agent

Handles a customer's refund request from message to outcome. The goal: the process can be
killed at any point and no refund is ever paid twice.

**Status:** milestone 6 of 9. Tickets go from message to outcome and survive crashes at every step.
Claude can read the messages and write the replies. A reviewer approves or rejects through the API; there
is no web page yet.

Everything runs locally with fictional data, except calls to the language model if you turn it on. No
real payment provider is involved.

## Run it

Needs Docker (with Compose), `make` and `python3`.

```bash
make up
```

This writes random passwords and login tokens to `.env`, then starts PostgreSQL, a worker, the API on
<http://127.0.0.1:8000/docs> and the mock payments service, which is reachable only from the other
containers. Log in to the API with a token from `.env`: there is one per customer and one for the
reviewer. This is a demo login, not real authentication.

### Approve a refund

Refunds above 50.00 USD and unusual requests wait for a reviewer. With the reviewer's token from `.env`,
`GET /reviews` lists them and `POST /reviews/{decision_id}` takes `{"verdict": "approved"}` or
`{"verdict": "rejected"}`. A waiting ticket survives a restart of everything, and sending the same
verdict twice is safe.

### With a real model

By default a free keyword-matching fake stands in for the language model. It only understands
messages like `My mug from order 1001 arrived broken.` To use Claude, set these in `.env` and run
`make up` again:

```
MODEL_PROVIDER=anthropic
ANTHROPIC_API_KEY=<your key>
```

Customer messages are then sent to Anthropic, and each call costs money. `MODEL_NAME` is optional;
[claude.py](src/refund_agent/app/claude.py) lists the choices and their prices. Tokens, latency and
cost of every call are stored in `app.model_calls`.

## Test it

```bash
make test
```

The tests are free and include 500 tickets handled by workers that are killed at random points.

```bash
make cases
```

This runs [ten hand-written cases](tests/cases.py) with Claude, prints each result and reply, and ends
with the total cost. It needs the API key above.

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
