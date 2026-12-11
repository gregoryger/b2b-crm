"""Trigram-индексы (pg_trgm) для поиска по подстроке: lower(колонка) LIKE '%запрос%'.

Без них поиск по названию, ФИО и email — полный перебор таблицы: на тысячах записей незаметно,
на сотнях тысяч — секунды. Индексы строятся по выражению lower(колонка), как в services/common.contains.
"""
from sqlalchemy import DDL, Index, event, func

from app.db.base import Base
from app.models.crm import Company, Contact, Deal, Lead

TRGM_COLUMNS = {
    "companies": (Company, ["name", "full_name"]),
    "contacts": (Contact, ["full_name", "email", "position"]),
    "deals": (Deal, ["title"]),
    "leads": (Lead, ["title", "company_name", "contact_name", "email"]),
}


def _trgm_index(table: str, model, column: str) -> Index:
    label = f"{column}_lower"
    return Index(f"ix_{table}_{column}_trgm", func.lower(getattr(model, column)).label(label),
                 postgresql_using="gin", postgresql_ops={label: "gin_trgm_ops"})


# Префиксный поиск по ИНН (LIKE '7701%'): обычный btree-индекс для LIKE подходит только при collation "C"
PREFIX_COLUMNS = {
    "companies": (Company, ["inn"]),
    "leads": (Lead, ["inn"]),
}


def _prefix_index(table: str, model, column: str) -> Index:
    return Index(f"ix_{table}_{column}_trgm", getattr(model, column),
                 postgresql_using="gin", postgresql_ops={column: "gin_trgm_ops"})


TRGM_INDEXES = ([_trgm_index(t, m, c) for t, (m, cols) in TRGM_COLUMNS.items() for c in cols]
                + [_prefix_index(t, m, c) for t, (m, cols) in PREFIX_COLUMNS.items() for c in cols])

# Для Base.metadata.create_all (тесты, первичная установка без миграций): расширение нужно до индексов
event.listen(Base.metadata, "before_create",
             DDL("CREATE EXTENSION IF NOT EXISTS pg_trgm").execute_if(dialect="postgresql"))
