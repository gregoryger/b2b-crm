"""Перешифровка зашифрованных полей (телефоны, секреты 2FA) текущим ключом.

Смена FIELD_ENCRYPTION_KEY без потери данных:

1. Сгенерируйте новый ключ:
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
2. В .env укажите оба ключа через запятую, новый первым: FIELD_ENCRYPTION_KEY=<новый>,<старый>
3. Перезапустите систему: docker compose up -d
4. Перешифруйте данные: docker compose exec backend python -m app.reencrypt_fields
5. Уберите старый ключ из .env и перезапустите систему ещё раз.

Команду можно запускать повторно. Значения, записанные до включения шифрования, тоже будут зашифрованы.
"""
from cryptography.fernet import InvalidToken
from sqlalchemy import String, select, type_coerce, update

from app.core.security import EncryptedString, reencrypt_token
from app.db.base import Base
from app.db.session import SessionLocal
import app.models  # noqa: F401 — регистрирует все таблицы в metadata

BATCH = 500


def encrypted_columns() -> list[tuple]:
    return [(table, column) for table in Base.metadata.sorted_tables for column in table.columns
            if isinstance(column.type, EncryptedString)]


def reencrypt() -> dict[str, tuple[int, int]]:
    """{таблица.поле: (перешифровано, не удалось расшифровать)}"""
    stats: dict[str, tuple[int, int]] = {}
    with SessionLocal() as db:
        for table, column in encrypted_columns():
            pk = next(iter(table.primary_key.columns))
            raw = type_coerce(column, String)  # читаем шифротекст как есть, без автоматической расшифровки
            rows = db.execute(select(pk, raw).where(column.is_not(None), column != "")).all()
            done = failed = 0
            for i in range(0, len(rows), BATCH):
                for row_id, value in rows[i:i + BATCH]:
                    try:
                        new_value = reencrypt_token(value)
                    except InvalidToken:  # не подходит ни один ключ — оставляем как есть
                        failed += 1
                        continue
                    db.execute(update(table).where(pk == row_id)
                               .values({column.name: type_coerce(new_value, String)}))
                    done += 1
                db.commit()
            stats[f"{table.name}.{column.name}"] = (done, failed)
    return stats


def main():
    failed_total = 0
    for name, (done, failed) in reencrypt().items():
        print(f"{name}: перешифровано — {done}" + (f", не удалось расшифровать — {failed}" if failed else ""))
        failed_total += failed
    if failed_total:
        print("Часть значений не расшифровывается ни одним ключом из FIELD_ENCRYPTION_KEY: "
              "добавьте через запятую ключ, которым они были зашифрованы, и запустите команду снова")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
