"""a per-brand switch for the high-value check

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-26 21:00:00

brands.high_value_check: whether a COD order at or above the brand's threshold goes straight to the
desk. On by default, so every existing brand keeps today's behaviour; switched off, the bot handles
that brand's NDRs whatever the amount.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0007'
down_revision: Union[str, Sequence[str], None] = '0006'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('brands', sa.Column('high_value_check', sa.Boolean(), server_default=sa.text('true'),
                                      nullable=False))


def downgrade() -> None:
    op.drop_column('brands', 'high_value_check')
