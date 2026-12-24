"""desk console and web chat (Phase 4)

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-25 12:00:00

conversations: who holds it at the desk (OPS-05 claim, OPS-04 takeover) and when anything last
happened (the console's live list is sorted by it). `last_activity_at` starts at the newest message,
or the conversation's start.

messages: `author` is the agent's name on a desk message (`sender = 'agent'`).

brands (PHASE_04 D15): two rules per brand that the desk can change: the COD amount at or above which
an NDR goes straight to the desk (empty = HIGH_VALUE_THRESHOLD), and whether paying online is offered.
A brand without a row uses the defaults.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0006'
down_revision: Union[str, Sequence[str], None] = '0005'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('conversations', sa.Column('claimed_by', sa.String(length=80), nullable=True))
    op.add_column('conversations', sa.Column('claimed_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('conversations', sa.Column('taken_over_by', sa.String(length=80), nullable=True))
    op.add_column('conversations', sa.Column('taken_over_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('conversations', sa.Column('last_activity_at', sa.DateTime(timezone=True),
                                             server_default=sa.func.now(), nullable=False))
    op.execute("UPDATE conversations c SET last_activity_at = COALESCE("
               "(SELECT max(m.created_at) FROM messages m WHERE m.conversation_id = c.id), c.created_at)")
    op.create_index('ix_conversations_activity', 'conversations', ['last_activity_at'])
    op.add_column('messages', sa.Column('author', sa.String(length=80), nullable=True))
    op.create_table(
        'brands',
        sa.Column('name', sa.String(length=100), primary_key=True),
        sa.Column('high_value_threshold', sa.Numeric(10, 2), nullable=True),
        sa.Column('prepaid_allowed', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column('updated_by', sa.String(length=80), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table('brands')
    op.drop_column('messages', 'author')
    op.drop_index('ix_conversations_activity', table_name='conversations')
    op.drop_column('conversations', 'last_activity_at')
    op.drop_column('conversations', 'taken_over_at')
    op.drop_column('conversations', 'taken_over_by')
    op.drop_column('conversations', 'claimed_at')
    op.drop_column('conversations', 'claimed_by')
