"""Tie decisions and replies to the job that made them, and allow one running job per ticket."""

from alembic import op

revision = "app_0004"
down_revision = "app_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
ALTER TABLE app.decisions
    ADD COLUMN job_id BIGINT,
    ADD CONSTRAINT fk_decisions_job_id FOREIGN KEY (job_id) REFERENCES app.jobs (id),
    ADD CONSTRAINT uq_decisions_job_id UNIQUE (job_id);

ALTER TABLE app.messages
    ADD COLUMN job_id BIGINT,
    ADD CONSTRAINT fk_messages_job_id FOREIGN KEY (job_id) REFERENCES app.jobs (id),
    ADD CONSTRAINT uq_messages_job_id UNIQUE (job_id);

CREATE UNIQUE INDEX uq_jobs_running_ticket ON app.jobs (ticket_id) WHERE status = 'running';
"""
    )


def downgrade() -> None:
    op.execute(
        """
DROP INDEX app.uq_jobs_running_ticket;
ALTER TABLE app.messages DROP COLUMN job_id;
ALTER TABLE app.decisions DROP COLUMN job_id;
"""
    )
