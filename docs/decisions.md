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
