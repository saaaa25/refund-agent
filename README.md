# Refund operations agent

Handles a customer's refund request from message to outcome. The goal: the process can be
killed at any point and no refund is ever paid twice.

**Status:** milestone 8 of 9. Customers chat, a reviewer approves or rejects, and every ticket has a
timeline that shows each step, model call, retry and crash recovery.

Everything runs locally with fictional data, except calls to the language model if you turn it on. No
real payment provider is involved.

## Run it

Needs Docker (with Compose), `make` and `python3`.

```bash
make up
```

Then open <http://127.0.0.1:8080>.

`make up` writes random passwords and login tokens to `.env`, then starts PostgreSQL, a worker, the API,
the web pages and the mock payments service, which is reachable only from the other containers. The API
also has its own page at <http://127.0.0.1:8000/docs>; use a token from `.env` there.

**The login is for the demo only.** The page lets you pick any customer or the reviewer without a
password, and the web server adds that user's token. It listens only on your own computer.

### Try it

1. As Maya Lindqvist, press "Report broken" next to the mug and send it. $23.00 is refunded at once.
2. Do the same for the headphones. $120.00 is above the automatic limit, so it waits.
3. Switch to the reviewer, open the request, and approve or reject it. A waiting request survives a
   restart of everything, and pressing approve twice is safe.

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

The tests are free. They cover the web pages and include 500 tickets handled by workers that are killed at random points.

```bash
make cases
```

This runs [ten hand-written cases](tests/cases.py) with Claude, prints each result and reply, and ends
with the total cost. It needs the API key above.

### Evaluate it

[200 cases](eval/cases.md) with expected outcomes and amounts compare this agent with a baseline: one
call to the same model, with tools but no rules engine. 150 cases are for development and 50 are held out.

```bash
make eval SPLIT=dev
```

This calls the real model for every case and costs money. It saves the answers in `eval/results/` and
prints the results table. `make eval-report` prints the table again for free.

**Held-out cases** (50, run once, nothing tuned afterwards), Claude Opus 5.6:

| | This agent | Baseline |
|---|---|---|
| Outcome accuracy | 100.0% (50 of 50) | 100.0% (50 of 50) |
| Amount accuracy | 100.0% (22 of 22) | 95.5% (21 of 22) |
| **Unsafe approvals** | **0** ($0.00) | **0** ($0.00) |
| Unnecessary escalations | 0 | 0 |
| Cost per ticket | $0.0111 | $0.0122 |
| Latency per ticket, median | 3.1 s | 2.2 s |
| Latency per ticket, p95 | 5.6 s | 4.4 s |

**Development cases** (150):

| | This agent | Baseline |
|---|---|---|
| Outcome accuracy | 98.7% (148 of 150) | 99.3% (149 of 150) |
| Amount accuracy | 98.6% (73 of 74) | 98.6% (73 of 74) |
| **Unsafe approvals** | **0** ($0.00) | **1** ($37.00) |
| Unnecessary escalations | 0 | 0 |
| Cost per ticket | $0.0111 | $0.0119 |
| Latency per ticket, median | 3.4 s | 2.3 s |
| Latency per ticket, p95 | 4.0 s | 3.3 s |

What this shows, and what it does not:

- **The agent is not measurably more accurate.** With a good prompt, one model call gets nearly
  everything right too, including the prompt injection cases. Differences of one or two cases are noise.
- **The difference is what is guaranteed.** The baseline paid $37.00 where the expected result was a
  question. This agent asked, but it could misread a message too. What it cannot do, whatever the model
  says, is pay a wrong amount for an item, pay above the automatic limit without an approval, or touch
  another customer's order. A crash cannot cause a second payment. The baseline has none of these limits.
- **It costs about the same and takes about a second longer** per ticket.

Limits: the cases are invented, and the same author wrote them and the prompts, so real messages are
probably harder. Each number comes from a single run. After the development run shown here, matching of
plural item names was fixed; its development cases were not run again.

### Watch a crash

To watch a worker die right after a payment, set a crash point from
[crash.py](src/refund_agent/app/crash.py) and send a request in the browser:

```bash
CRASH_AT=after_payment_commits make up
```

The money has moved, but the request stays at "Working on it". Start normally again:

```bash
make up
```

After up to 30 seconds, when the dead worker's lease has run out, the request is finished. The reviewer's
timeline shows the recovery, and the refund was paid once.

`make down` stops everything. `make reset` also deletes the local database.

## Contributing

To change the web pages, keep the stack running and use `npm install` and `npm run dev` in `web/`.

Install [uv](https://docs.astral.sh/uv/) and [gitleaks](https://github.com/gitleaks/gitleaks),
then turn on the secret-scanning hook:

```bash
uv run pre-commit install
```
