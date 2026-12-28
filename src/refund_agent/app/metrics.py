from sqlalchemy import Connection, text

# The seeded refund history has negative ids and does not count.
SUMMARY = text(
    """
    SELECT
        (SELECT coalesce(jsonb_object_agg(status, n), '{}') FROM (
            SELECT status, count(*) AS n FROM app.tickets WHERE id > 0 GROUP BY status) AS by_status) AS tickets,
        paid.refunds, paid.refunded_cents,
        (SELECT count(*) FROM app.events WHERE type = 'job_recovered') AS crashes_recovered,
        calls.*
    FROM
        (SELECT count(*) AS refunds, coalesce(sum(amount_cents), 0)::bigint AS refunded_cents
            FROM app.refund_intents WHERE status = 'succeeded' AND ticket_id > 0) AS paid,
        (SELECT count(*) AS model_calls,
            coalesce(sum(input_tokens), 0)::bigint AS input_tokens,
            coalesce(sum(output_tokens), 0)::bigint AS output_tokens,
            coalesce(sum(cost_usd), 0) AS cost_usd,
            percentile_disc(0.5) WITHIN GROUP (ORDER BY latency_ms) AS median_latency_ms,
            percentile_disc(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95_latency_ms
            FROM app.model_calls) AS calls
    """
)


def summary(conn: Connection) -> dict:
    return conn.execute(SUMMARY).one()._asdict()
