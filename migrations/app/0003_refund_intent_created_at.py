"""Record when a refund intent was created, for the repeated refunds rule."""

from alembic import op

revision = "app_0003"
down_revision = "app_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE app.refund_intents ADD COLUMN created_at TIMESTAMPTZ NOT NULL DEFAULT now()")


def downgrade() -> None:
    op.execute("ALTER TABLE app.refund_intents DROP COLUMN created_at")
