"""auth hardening: TOTP replay protection

Revision ID: 3f6c2b9d1e47
Revises: 8505af65a721
Create Date: 2026-12-11 12:00:00
"""
from alembic import op
import sqlalchemy as sa

revision = '3f6c2b9d1e47'
down_revision = '8505af65a721'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('users', sa.Column('totp_last_counter', sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column('users', 'totp_last_counter')
