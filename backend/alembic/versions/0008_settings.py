"""settings the desk can change: the night pause first

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-26 23:30:00

settings: one row per setting, its value as JSON, and who changed it last. No row = the value from
.env. The first one is `quiet_hours` {"enabled", "start", "end"}: the night pause on openers and
reminders (QUIET_HOURS), which the desk can now switch off or move.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = '0008'
down_revision: Union[str, Sequence[str], None] = '0007'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'settings',
        sa.Column('key', sa.String(length=60), primary_key=True),
        sa.Column('value', postgresql.JSONB(), nullable=False),
        sa.Column('updated_by', sa.String(length=80), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table('settings')
