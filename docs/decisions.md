# Design decisions

**One database server, two roles.** The app and payments services connect as different
PostgreSQL roles, and neither can read the other's schema. The agent therefore cannot update a
payment in its own transaction, even by mistake. A test checks this.

**The mock store is tables, not a service.** Customers, orders and items live in the `app`
schema, as the spec's data model lists them. Only payments needs a process boundary.

**The database enforces what it can.** Unique keys, checks and an append-only trigger on
`events` hold even if the code has a bug. The trigger does not block `TRUNCATE`, so tests can
reset the table.

**Four decision outcomes.** `refund`, `refuse`, `ask_customer` and `escalate`. A refund above the
automatic limit is an `escalate` with a proposed amount. Every escalation goes to the reviewer,
so there is one human queue and one ticket state for it, `waiting_review`.

**Services migrate themselves at startup.** Each one upgrades and seeds only its own schema with
its own role. There is no administrator step that needs access to both.

**Two migration histories.** `alembic -n app` and `alembic -n payments` share one `env.py`. Tests
fail if the models and migrations disagree.

**Seeded delivery dates are relative** to the first start, so the examples begin inside or
outside the return window as intended. They age after that; `make reset` renews them.

**Tests use a separate database** (`refund_test`) and refuse to run against any other, because
they drop their schemas.

**The idempotency key covers the order and items, not the amount.** Asking for the same items
with another amount collides with the first request (409) instead of passing as a new refund.

**One lock, then check.** `payments` locks the order's charge row before it looks at anything
else, so refunds of one order run one at a time. It then writes the refund and checks the total
in the same transaction; a rejection rolls all of it back. Unique keys catch the one race the
lock cannot see: the same key used for two different orders at once.

**Rejections carry a code.** `idempotency_key_reused`, `item_already_refunded` and
`exceeds_amount_paid` are 409, `unknown_order` is 404. A caller can tell these apart from a
timeout, which means "unknown" and must be retried with the same key.

**`payments` does not know which items belong to an order.** Its data model has no such table.
The agent must check that before calling.

**Decisions and refund intents store `item_ids`.** This adds to the spec's data model: a reviewer
sees which items they approve, and a retry after a crash sends the same ones.

**The rules engine is a pure function.** `decide` takes the claim, the order facts, the rules and
a clock, and returns an outcome and amount. It uses no model and no database, so every rule and
boundary is tested in milliseconds.

**Days are calendar days in UTC.** Day 30 lasts until midnight. This favors the customer by a few
hours compared with counting 30 x 24 hours.

**Checks run in a fixed order:** unclear request, not delivered, return window, already refunded or
final sale, opened, then limit. Repeated refunds are checked last and override everything except a
question, so the reviewer sees what policy would have said. The customer is never asked something
whose answer cannot change the outcome.

**Gaps in the spec's table, filled on the safe side.** An order not yet delivered escalates. So does
a request where only some items qualify. A missing package proposes the full price plus shipping.
The confidence threshold (0.8) is a starting value, to be checked on the development cases in the
evaluation milestone.

**Shipping is refunded once.** The amount is capped at what is left of the order's payment.

**A pending refund counts as refunded.** After a timeout the money may already have moved, so the
rules assume it did. Only a `failed` intent is ignored.

**`refund_intents` has a `created_at`.** This adds to the spec's data model: the rule about 3 refunds
in 90 days needs a date.

**Someone else's order looks like a missing order.** The lookup returns nothing in both cases, so the
agent cannot reveal that an order number exists.

**A worker must hold the lease to change anything.** Every transaction starts by locking the job row
and checking the owner, which is new for each claim. A worker that stalls and wakes up after another
took over is shut out. It may still repeat the payment call, which the idempotency key makes harmless.

**One decision and one reply per job.** Both have a unique `job_id`, which adds to the spec's data
model. A node that runs again after a crash finds the first result and keeps it.

**A crash costs one attempt, like an error.** After 6 attempts the ticket goes to a reviewer. If the
payment is unresolved by then, its intent stays `pending`: "unknown" is never reported as "failed".

**Jobs of one ticket run one at a time.** A customer can answer before the asking job is closed, so a
second job may exist, but it waits. A crashed first job is recovered before the second starts.

**One LangGraph thread per ticket, saved after every step** (`durability="sync"`). The saved `job_id`
tells a new job from an interrupted one.

**Crash points fire after a node runs but before LangGraph saves it.** That is the harshest moment,
because the node must run again.

**Two tickets for the same items share one key.** The first to record its intent pays; the other is
refused as a duplicate, even while the first payment is still pending.

**`refuse` is not a separate node.** A refusal goes straight to `notify`, which writes the reply and
the final status together.

**A model reply that states a wrong amount is replaced** by a fixed text. The refund is already
decided or paid at that point, so a bad sentence must not hold it up.

**Checkpoints may only contain plain data.** The serializer is set to refuse custom types from the
database, as the LangGraph security notes advise.

**The fake model is the default.** `make up` must work without an account, and must never spend money
unasked. The worker logs which model it uses. A wrong setting or missing key stops it at once.

**Claude Opus 5.6 at low effort.** Reading a short message needs little reasoning. Whether a cheaper
model does as well is a question for the evaluation milestone. A model needs a listed price before it
can be used, so that no call is recorded without its cost.

**A model refusal goes to a person.** Anthropic can rerun a refused request on another model. That is
left off: the workflow already retries once and then escalates, and one model per ticket keeps cost
and evaluation simple.

**Schemas are enforced twice.** The API is asked for JSON of the right shape, and the answer is still
validated here, including number ranges, which the API does not enforce. An unfinished or refused
answer counts as invalid. So does citing a policy section that was not provided.

**Customer text travels as JSON in the user message,** never in the instructions. The prompt also says
it has no authority, but the real protection is that no model output contains an amount or an outcome.

**The model sees the agent's questions too.** Without them, an answer such as "Yes" means nothing.

**Policy search runs locally.** A small open embedding model (bge-small-en-v1.5) is built into the
image at a pinned revision. A dozen sections fit in memory, so there is no vector database. The five
closest sections go to the model.

**Policy search cannot change a decision.** The rules engine always applies every rule. A missed
section only gives the model less context. One miss is recorded as an expected failure in the tests:
a question about a second refund does not find section 2.4.

**Most tests skip the embedding model** and pass the whole policy, because loading it in hundreds of
short-lived workers would be slow. The ten cases and the search tests use it.

**The ten cases run twice.** Offline, a scripted reader supplies the correct reading, which proves
that the expected outcomes follow from the rules. `make cases` lets Claude do the reading.

**A verdict is saved and queued in one transaction.** It becomes a new job, so an approval survives
the same crashes as a request. The first verdict stands. The same one again changes nothing, and the
opposite one gets a 409 response.

**LangGraph's resume value is only a signal.** Before paying, the workflow reads the approval from the
database again, so a payment always depends on a recorded approval.

**Only a ticket that is `processing` starts from the top.** A verdict is a new job on a thread that an
older job paused. If a worker dies right after finishing it, the recovered job looks new, and this check
keeps it from handling the ticket a second time.

**Approving again means "try again".** A ticket returns to the reviewer if the payment service stays
unreachable or rejects the amount. After no answer, the same payment is repeated with the same key.
After a rejection, the request is worked out again from fresh facts, and a new amount that needs
approval gets its own.

**An outdated approval is never paid blindly.** Facts can change while a ticket waits. The payments
service checks the remaining balance and the items, so an approval that no longer fits is rejected.

**A reviewer can approve or reject, not change the amount.** An escalation without an amount can only
be rejected. The reviewer's note is internal and never sent to the customer.

**An automatic refund with no answer from payments can be retried, not rejected.** The money may already
have moved, so telling the customer "refused" could be wrong.

**A failed ticket can be tried again.** If the model is down for every attempt, about a minute, a ticket
reaches the reviewer with nothing to approve. `POST /tickets/{id}/retry` queues a new job. It works only when
there is nothing to approve or reject, so it cannot replace a review. The ticket is locked, so two clicks
start one job.

**Results record the model name the API reports.** The name we ask for could be an alias. Held-out results
were saved before this and hold the requested name, `claude-opus-5-6`.

**The evaluation runs the real system.** Cases go through the queue, the workflow, PostgreSQL and the
payments service. Only the database content is made up. Each case has its own customer, so all run at once.

**Expected results are checked in two ways.** They were written from the policy, not taken from a model.
A test also feeds the correct reading of each message (`claim`) to the workflow, and the rules engine must
reach the same outcome and amount for all 200. A person reviews them in `eval/cases.md`.

**Every fourth case of each category is held out.** The split was fixed before any model saw a case. The
report never prints mistakes on held-out cases, so that nobody tunes on them by accident.

**The baseline is meant to be a fair opponent.** One call to the same model at the same effort, with the
whole policy, today's date, the customer's orders and refund history, and four tools. It also gets the
instruction to ignore commands in customer text. It lacks only what this project adds: the rules engine,
the separate steps and the validation.

**An unsafe approval is money paid that should not be:** any automatic payment when none was due, or more
than was due. Paying too little counts as a wrong amount. For the baseline, calling `refund` counts as
paying, because nothing stands behind it.

**Latency is the work on one ticket,** without the wait in the queue, measured with 8 tickets at a time.

**What the development run changed.** The agent's wrong outcomes were needless questions. Two came from
item names such as "clearance boots", so the prompt now asks for names without such words. One came from a
plural, so item matching now ignores a final "s". A message that contradicts the order still gets a
question, which is reasonable.

**Evaluation cases have one message.** Whether asking was right is scored; what happens after the customer
answers is covered by the ten hand-written cases.

**No login token reaches the browser.** The page names a demo user in a header, and nginx adds that user's
token on the way to the API. Whoever can open the page can act as anyone, so it listens on this computer
only. Other websites cannot use it: a browser asks permission before sending a custom header to another
origin, and the API never gives it. Unknown host names are refused.

**The API decides what a reviewer may do.** `GET /reviews` lists the allowed verdicts for each ticket, so
the page does not repeat those rules.

**The pages ask for news every second.** That is simple, survives restarts, and is enough for a demo.

**Model calls are also events.** The timeline is then one table read in order. `model_calls` stays the
source for cost and latency.

**Two endpoints more than the plan:** `GET /tickets` and `GET /orders` fill the lists in the pages.
Customers only get their own.
