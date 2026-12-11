"""Пересчёт «слепого индекса» телефонов (поиск по номеру) с текущим ключом.

Запускать после того, как в .env задан или изменён BLIND_INDEX_KEY:

    docker compose exec backend python -m app.rehash_phones

Телефоны хранятся зашифрованными (FIELD_ENCRYPTION_KEY), поэтому индекс можно построить заново
из самих номеров. Команду можно запускать повторно — результат не меняется.
"""
from sqlalchemy import select

from app.core.security import phone_hash
from app.db.session import SessionLocal
from app.models import Company, Contact, Lead

# модель -> [(поле с телефоном, поле с индексом)]
FIELDS = {
    Company: [("phone", "phone_hash")],
    Contact: [("phone_mobile", "phone_mobile_hash"), ("phone_work", "phone_work_hash")],
    Lead: [("phone", "phone_hash")],
}
BATCH = 500


def rehash() -> dict[str, int]:
    stats = {}
    with SessionLocal() as db:
        for model, pairs in FIELDS.items():
            changed = 0
            for obj in db.scalars(select(model).order_by(model.id).execution_options(yield_per=BATCH)):
                for phone_field, hash_field in pairs:
                    value = phone_hash(getattr(obj, phone_field))
                    if getattr(obj, hash_field) != value:
                        setattr(obj, hash_field, value)
                        changed += 1
            db.commit()
            stats[model.__tablename__] = changed
    return stats


def main():
    for table, changed in rehash().items():
        print(f"{table}: обновлено индексов — {changed}")


if __name__ == "__main__":
    main()
