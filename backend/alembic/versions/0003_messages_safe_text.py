"""messages.safe_text

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-23 21:00:00

The masked copy of each message that the model sees (T10: history is reloaded
from the database every turn).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0003'
down_revision: Union[str, Sequence[str], None] = '0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('messages', sa.Column('safe_text', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('messages', 'safe_text')
