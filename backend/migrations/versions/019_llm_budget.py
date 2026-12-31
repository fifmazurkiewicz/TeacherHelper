"""Reserve monthly allowance independently of chat output."""

import sqlalchemy as sa
from alembic import op

revision = "019_llm_budget"
down_revision = "018_kie_tasks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "llm_budget_reservations",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("amount", sa.Numeric(16, 8), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    # Old processes ignore holds. Keep accounting evidence on rollback.
    pass
