"""trigram indexes for substring search

Revision ID: 7a1e5c3d9b20
Revises: 3f6c2b9d1e47
Create Date: 2026-12-11 15:00:00
"""
from alembic import op

revision = '7a1e5c3d9b20'
down_revision = '3f6c2b9d1e47'
branch_labels = None
depends_on = None

# Должно совпадать с app/models/search.py
INDEXES = {
    "companies": ["name", "full_name"],
    "contacts": ["full_name", "email", "position"],
    "deals": ["title"],
    "leads": ["title", "company_name", "contact_name", "email"],
}
# Префиксный поиск по ИНН — индекс по самой колонке, без lower()
PREFIX_INDEXES = {"companies": ["inn"], "leads": ["inn"]}


def upgrade() -> None:
    # pg_trgm — «доверенное» расширение (PostgreSQL 13+): владелец БД может подключить его без суперпользователя
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    for table, columns in INDEXES.items():
        for column in columns:
            op.execute(f"CREATE INDEX IF NOT EXISTS ix_{table}_{column}_trgm ON {table} "
                       f"USING gin (lower({column}) gin_trgm_ops)")
    for table, columns in PREFIX_INDEXES.items():
        for column in columns:
            op.execute(f"CREATE INDEX IF NOT EXISTS ix_{table}_{column}_trgm ON {table} USING gin ({column} gin_trgm_ops)")


def downgrade() -> None:
    for table, columns in (*INDEXES.items(), *PREFIX_INDEXES.items()):
        for column in columns:
            op.execute(f"DROP INDEX IF EXISTS ix_{table}_{column}_trgm")
