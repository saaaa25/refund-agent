# Refund operations agent

Handles a customer's refund request from message to outcome. The goal: the process can be
killed at any point and no refund is ever paid twice.

**Status:** milestone 3 of 9. The rules engine decides every outcome and amount from
[the policy](policy/refund-policy.md), and the mock payments service refuses to pay a refund twice.
The agent that connects them does not exist yet.

Everything runs locally with fictional data. No real payment provider is involved.

## Run it

Needs Docker (with Compose), `make` and `python3`.

```bash
make up
```

This writes random passwords and login tokens to `.env`, then starts PostgreSQL, the API on
<http://127.0.0.1:8000/docs> and the mock payments service, which is reachable only from the
other containers.

```bash
make test
```

`make down` stops everything. `make reset` also deletes the local database.

## Contributing

Install [uv](https://docs.astral.sh/uv/) and [gitleaks](https://github.com/gitleaks/gitleaks),
then turn on the secret-scanning hook:

```bash
uv run pre-commit install
```
