"""silence timers and NDR intake (Phase 3)

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-25 09:00:00

conversations: the silence deadline (TIME-01). `silence_deadline` is when the timer acts next,
`silence_stage` what it does then (waiting: a reminder is due; reminded: the no-reply step), and
`reminders_sent` is never reset, so one reminder is the most a conversation ever gets.

ndrs: what the feed reader saw (INT-01/02). `last_seen_open_at` is the last time the NDR was in the
open feed; `new_arrival` marks NDRs first seen after the first full read (they go first, INT-03).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0005'
down_revision: Union[str, Sequence[str], None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('conversations', sa.Column('silence_deadline', sa.DateTime(timezone=True), nullable=True))
    op.add_column('conversations', sa.Column('silence_stage', sa.String(length=10), nullable=True))
    op.add_column('conversations', sa.Column('reminders_sent', sa.SmallInteger(), server_default=sa.text('0'),
                                             nullable=False))
    op.create_index('ix_conversations_silence', 'conversations', ['silence_deadline'],
                    postgresql_where=sa.text('silence_deadline IS NOT NULL'))
    op.add_column('ndrs', sa.Column('new_arrival', sa.Boolean(), server_default=sa.text('false'), nullable=False))
    op.add_column('ndrs', sa.Column('last_seen_open_at', sa.DateTime(timezone=True), nullable=True))
    op.create_index('ix_ndrs_key_seen', 'ndrs', ['tms_key_id', 'last_seen_open_at'])


def downgrade() -> None:
    op.drop_index('ix_ndrs_key_seen', table_name='ndrs')
    op.drop_column('ndrs', 'last_seen_open_at')
    op.drop_column('ndrs', 'new_arrival')
    op.drop_index('ix_conversations_silence', table_name='conversations')
    op.drop_column('conversations', 'reminders_sent')
    op.drop_column('conversations', 'silence_stage')
    op.drop_column('conversations', 'silence_deadline')
