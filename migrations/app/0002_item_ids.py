"""Record which items a decision and a refund intent cover."""

from alembic import op

revision = "app_0002"
down_revision = "app_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # No default: both tables are still empty at this point in the project.
    op.execute(
        """
ALTER TABLE app.decisions
    ADD COLUMN item_ids BIGINT[] NOT NULL,
    ADD CONSTRAINT ck_decisions_items CHECK (outcome <> 'refund' OR cardinality(item_ids) > 0);

ALTER TABLE app.refund_intents
    ADD COLUMN item_ids BIGINT[] NOT NULL,
    ADD CONSTRAINT ck_refund_intents_items CHECK (cardinality(item_ids) > 0);
"""
    )


def downgrade() -> None:
    op.execute(
        """
ALTER TABLE app.refund_intents DROP COLUMN item_ids;
ALTER TABLE app.decisions DROP COLUMN item_ids;
"""
    )
