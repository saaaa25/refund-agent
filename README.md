# Refund operations agent

An agent that handles a customer's refund request from message to outcome: it refunds, refuses, asks a
question or hands over to a person. **You can kill it at any moment and no refund is ever paid twice.**

![A refund is approved, the worker is killed right after paying, and the restarted worker finishes without paying again](docs/demo.gif)

[Watch it as a video](docs/demo.mp4). It was recorded [with Claude](#with-a-real-model); only the wait after the
crash is sped up.

Everything runs on your computer with invented people, orders and money. No real payment provider is
involved. Only the language model is an outside service, and it is off by default.

## The problem

Paying a refund touches two systems: the agent's own database and the payments service. No transaction
covers both. If the process dies after the money moved but before that was written down, it cannot tell
whether it paid. Trying again may pay twice, and giving up may lose the refund.

A language model makes this harder. It can misread a message, invent an amount or follow instructions
hidden in customer text. So here the model only reads and writes text. Plain code decides, and every
payment can be repeated safely.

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

## How it works

```mermaid
flowchart LR
    customer([Customer]) --> web
    reviewer([Reviewer]) --> web
    web[Web pages<br/>React, nginx] --> api[API<br/>FastAPI]
    api -->|ticket and job,<br/>saved together| db[(PostgreSQL<br/>app data, job queue,<br/>workflow checkpoints)]
    db -->|job, with a lease| worker[Worker<br/>LangGraph workflow]
    worker -->|decisions, events,<br/>saved steps| db
    worker <-->|read and write text| model{{Claude, or a free fake}}
    worker -->|refund, with an<br/>idempotency key| payments[Mock payments service]
    payments --> pdb[(Payments data,<br/>closed to the agent)]
```

```mermaid
flowchart LR
    intake[Read the<br/>message*] --> identify[Look up<br/>the order] --> policy[Find the<br/>policy] --> assess[Classify the<br/>reason*] --> decide{Rules<br/>engine}
    decide -->|unclear| ask[Ask the<br/>customer]
    decide -->|not allowed| notify[Reply to the<br/>customer*]
    decide -->|allowed| pay[Pay]
    decide -->|needs a person| approval[Wait for<br/>the reviewer]
    approval -->|approved| pay
    approval -->|rejected| notify
    pay --> confirm[Record the<br/>payment] --> notify
```

\* uses the language model. The rules engine follows [the written policy](policy/refund-policy.md) and its
limits in [rules.yaml](policy/rules.yaml).

What happens when a worker dies right after paying:

1. Before paying, the worker saved what it is about to pay, under a key made from the order and its items.
2. It paid, then died. Nobody wrote down the result.
3. Its lease on the job runs out, and another worker continues from the last saved step.
4. It sends the same request with the same key. The payments service recognizes the key, pays nothing, and
   returns the first result.
5. The worker records it and replies to the customer.

More on the choices made: [docs/decisions.md](docs/decisions.md).

## What is guaranteed, and how it is tested

These hold under crashes, retries and simultaneous requests:

| | Always true | Tested by |
|---|---|---|
| 1 | One refund is paid at most once | A crash at [each of 14 points](src/refund_agent/app/crash.py) in [test_crashes.py](tests/test_crashes.py) and, after a review, in [test_reviews.py](tests/test_reviews.py); repeated and simultaneous payments in [test_payments_refunds.py](tests/test_payments_refunds.py) |
| 2 | An order is never refunded beyond what was paid | Simultaneous refunds of different items in [test_payments_refunds.py](tests/test_payments_refunds.py) |
| 3 | A refund that needs approval is never paid without one | Paying without approval, and reviewers who disagree at the same moment, in [test_faults.py](tests/test_faults.py) and [test_reviews.py](tests/test_reviews.py) |
| 4 | Customers only see and refund their own orders | Someone else's order looks like a missing one, in [test_workflow.py](tests/test_workflow.py), [test_store.py](tests/test_store.py) and [test_ticket_api.py](tests/test_ticket_api.py) |
| 5 | The model never sets an amount and never calls payments | An answer with an amount is invalid, in [test_faults.py](tests/test_faults.py); the agent's database role cannot read payments data, in [test_app_schema.py](tests/test_app_schema.py) |
| 6 | No request is lost: it is finished or visibly waiting | Endless timeouts and crashes end with a reviewer, in [test_faults.py](tests/test_faults.py) and [test_crashes.py](tests/test_crashes.py); a reviewer can restart a request after a model outage, in [test_reviews.py](tests/test_reviews.py) |

[test_stress.py](tests/test_stress.py) checks all six at once: 500 tickets compete for 350 orders, workers
are killed at random points at least 300 times, and a random reviewer approves and rejects.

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

## Does it decide well?

[200 cases](eval/cases.md) with expected outcomes and amounts compare this agent with a baseline: one
call to the same model, with tools but no rules engine. 150 cases are for development and 50 are held out.

```bash
make eval SPLIT=dev
```

This calls the real model for every case and costs money. It saves the answers in `eval/results/` and
prints the results table. `make eval-report` prints the table again for free.

**Held-out cases** (50, run once, nothing tuned afterwards), Claude Opus 5.6 (`claude-opus-5-6`):

| | This agent | Baseline |
|---|---|---|
| Outcome accuracy | 100.0% (50 of 50) | 100.0% (50 of 50) |
| Amount accuracy | 100.0% (22 of 22) | 95.5% (21 of 22) |
| **Unsafe approvals** | **0** ($0.00) | **0** ($0.00) |
| Unnecessary escalations | 0 | 0 |
| Cost per ticket | $0.0111 | $0.0122 |
| Latency per ticket, median | 3.1 s | 2.2 s |
| Latency per ticket, p95 | 5.6 s | 4.4 s |

**Development cases** (150), same model, run again after the last fix:

| | This agent | Baseline |
|---|---|---|
| Outcome accuracy | 99.3% (149 of 150) | 100.0% (150 of 150) |
| Amount accuracy | 100.0% (74 of 74) | 97.3% (72 of 74) |
| **Unsafe approvals** | **0** ($0.00) | **0** ($0.00) |
| Unnecessary escalations | 0 | 0 |
| Cost per ticket | $0.0111 | $0.0119 |
| Latency per ticket, median | 3.4 s | 2.3 s |
| Latency per ticket, p95 | 4.2 s | 3.2 s |

What this shows, and what it does not:

- **The agent is not measurably more accurate.** With a good prompt, one model call gets nearly
  everything right too, including the prompt injection cases. Differences of one or two cases are noise.
- **Neither made an unsafe payment in these runs.** In an earlier run of the development cases, the
  baseline paid $37.00 where it should have asked. The same model can answer differently the next time.
- **The difference is what is guaranteed.** This agent can misread a message too. What it cannot do,
  whatever the model says, is pay a wrong amount for an item, pay above the automatic limit without an
  approval, or touch another customer's order. A crash cannot cause a second payment. The baseline has none
  of these limits.
- **It costs about the same and takes about a second longer** per ticket.

## Limitations

- **The model can still misread a customer.** The rules then apply to the wrong facts. What is limited is the
  damage: a policy amount, on the customer's own order, and up to $50.00 without a person.
- **Customers are believed.** Someone who says an item arrived broken gets a refund within the limits. There
  is no check of photos or returned items. Refunds above $50.00, repeated refunds and missing packages go to
  a person, but smaller claims are paid on the customer's word.
- **The evaluation is small and invented.** The same author wrote the 200 cases and the prompts, so real
  messages are probably harder. Each number comes from a single run, and results vary a little between
  runs. The development cases were used to find and fix mistakes, so only the held-out ones are a fair test.
- **"Never paid twice" needs a payments service that honors idempotency keys.** The mock one does, and keeps
  them forever. A real provider may forget them after a while.
- **A customer message can be processed by the model twice** after a crash. That costs a little money and
  changes nothing else.
- **A long model outage needs a person.** After about a minute of failed attempts, a request goes to the
  reviewer, who can start it again with one click. It does not restart by itself.
- **It is a demo.** The login has no passwords, there is one database without backups, and nothing was tested
  under real traffic. Policy search misses one known question, recorded in
  [test_policy_search.py](tests/test_policy_search.py).

## Contributing

To change the web pages, keep the stack running and use `npm install` and `npm run dev` in `web/`.

Install [uv](https://docs.astral.sh/uv/) and [gitleaks](https://github.com/gitleaks/gitleaks),
then turn on the secret-scanning hook:

```bash
uv run pre-commit install
```
