"""opt_outs per TMS key

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-24 00:30:00

An opt-out now belongs to a phone within one TMS tenant: primary key (tms_key_id, phone).
Every NDR made with `POST /v1/sandbox/ndr` has the same phone, so the global list let one
tenant's STOP silence every other tenant.

Existing rows keep blocking where they were said: the tenant of the conversation named in
`source`. A row without a known conversation (a 409 OPTED_OUT from the TMS) is kept for every
tenant that has an NDR with that phone, so nobody who opted out is messaged again.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0004'
down_revision: Union[str, Sequence[str], None] = '0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('opt_outs', sa.Column('tms_key_id', sa.Integer(), nullable=True))
    op.drop_constraint('opt_outs_pkey', 'opt_outs', type_='primary')
    op.execute("""
        UPDATE opt_outs o SET tms_key_id = n.tms_key_id
        FROM conversations c JOIN ndrs n ON n.id = c.ndr_pk
        WHERE o.source = 'conversation:' || c.id
    """)
    op.execute("""
        INSERT INTO opt_outs (tms_key_id, phone, at, source)
        SELECT DISTINCT n.tms_key_id, o.phone, o.at, o.source
        FROM opt_outs o JOIN ndrs n ON n.phone = o.phone
        WHERE o.tms_key_id IS NULL
    """)
    op.execute("DELETE FROM opt_outs WHERE tms_key_id IS NULL")
    op.alter_column('opt_outs', 'tms_key_id', nullable=False)
    op.create_primary_key('opt_outs_pkey', 'opt_outs', ['tms_key_id', 'phone'])
    op.create_foreign_key('opt_outs_tms_key_id_fkey', 'opt_outs', 'tms_keys', ['tms_key_id'], ['id'])


def downgrade() -> None:
    op.drop_constraint('opt_outs_tms_key_id_fkey', 'opt_outs', type_='foreignkey')
    op.drop_constraint('opt_outs_pkey', 'opt_outs', type_='primary')
    op.execute("""
        DELETE FROM opt_outs a USING opt_outs b
        WHERE a.phone = b.phone AND (a.at, a.tms_key_id) > (b.at, b.tms_key_id)
    """)  # one row per phone again: the earliest
    op.drop_column('opt_outs', 'tms_key_id')
    op.create_primary_key('opt_outs_pkey', 'opt_outs', ['phone'])
