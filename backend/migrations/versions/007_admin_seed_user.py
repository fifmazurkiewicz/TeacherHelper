"""seed administrator account (role admin)

Revision ID: 007
Revises: 006
Create Date: 2026-04-19

Od 2.0.0 (logowanie tylko przez Google w Neon Auth) upgrade nic nie robi: konto z hasłem
nie da się zalogować, a rekord z losowym id blokowałby profil admina przy pierwszym logowaniu
(unikalny e-mail). Admin dostaje rolę przez ADMIN_EMAILS. Rewizja zostaje dla ciągłości łańcucha;
downgrade nadal usuwa ewentualny stary seed.
"""
from __future__ import annotations

import uuid
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "007"
down_revision: Union[str, None] = "006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Deterministyczny identyfikator rekordu seed — ten sam w upgrade i downgrade.
ADMIN_SEED_USER_ID = uuid.uuid5(uuid.NAMESPACE_DNS, "teacherhelper.admin.seed.v1")


def upgrade() -> None:
    return


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        sa.text("DELETE FROM users WHERE id = CAST(:id AS uuid)"),
        {"id": str(ADMIN_SEED_USER_ID)},
    )
