"""Bind KIE submissions to accounts without trusting legacy file metadata."""

import sqlalchemy as sa
from alembic import op

revision = "018_kie_tasks"
down_revision = "017_user_approval_notification"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "kie_tasks",
        sa.Column("task_id", sa.String(200), primary_key=True),
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_id", sa.UUID(), sa.ForeignKey("file_assets.id", ondelete="CASCADE")),
        sa.Column("completed", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.create_index("ix_kie_tasks_user_id", "kie_tasks", ["user_id"])
    op.create_table(
        "kie_outputs",
        sa.Column("task_id", sa.String(200), sa.ForeignKey("kie_tasks.task_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("audio_id", sa.String(256), primary_key=True),
        sa.Column(
            "file_id", sa.UUID(), sa.ForeignKey("file_assets.id", ondelete="CASCADE"), nullable=False, unique=True
        ),
    )


def downgrade() -> None:
    op.drop_table("kie_outputs")
    op.drop_table("kie_tasks")
