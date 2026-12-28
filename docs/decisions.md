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
