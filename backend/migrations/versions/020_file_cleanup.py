"""Pending object cleanup survives application rollback and restart."""

import sqlalchemy as sa
from alembic import op

revision = "020_file_cleanup"
down_revision = "019_llm_budget"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "file_cleanup",
        sa.Column("storage_key", sa.String(1024), primary_key=True),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_file_cleanup_due_at", "file_cleanup", ["due_at"])


def downgrade() -> None:
    # Preserve pending cleanup across application rollback.
    pass
