"""Регрессионные тесты надёжности: поиск, лимиты запросов, импорт, срок действия КП, шифрование полей."""
from datetime import date, timedelta

import pytest
from cryptography.fernet import Fernet, MultiFernet
from sqlalchemy import String, select, text, type_coerce, update

from app.db.session import SessionLocal, engine

API = "/api/v1"


# ---------- Поиск ----------

def test_search_wildcards_are_literal(manager):
    pct = manager.post("/companies", json={"name": "ООО «Скидка 100% Плюс»"}).json()
    plain = manager.post("/companies", json={"name": "ООО «Скидка 1005 Плюс»"}).json()
    ids = {i["id"] for i in manager.get("/companies", params={"q": "100%"}).json()["items"]}
    assert pct["id"] in ids and plain["id"] not in ids
    # «_» раньше означал «любой символ»
    under = manager.post("/companies", json={"name": "ООО «Склад_Север»"}).json()
    ids = {i["id"] for i in manager.get("/companies", params={"q": "склад_"}).json()["items"]}
    assert under["id"] in ids and plain["id"] not in ids


def test_company_search_by_name_inn_and_contact(manager):
    c = manager.post("/companies", json={"name": "ООО «Триграмма»", "inn": "7707083893"}).json()
    if "id" not in c:  # ИНН уже занят другим тестом — создаём без него
        c = manager.post("/companies", json={"name": "ООО «Триграмма»"}).json()
    manager.post("/contacts", json={"company_id": c["id"], "last_name": "Подстрокин", "first_name": "Иван"})
    for q in ("ТРИГРАММ", "подстрокин"):
        found = manager.get("/companies", params={"q": q}).json()["items"]
        assert any(i["id"] == c["id"] for i in found), q
    hits = manager.get("/search", params={"q": "Подстрокин"}).json()
    assert any(i["id"] == c["id"] for i in hits["companies"])


def test_trigram_indexes_exist():
    with engine.connect() as conn:
        names = set(conn.scalars(text("SELECT indexname FROM pg_indexes WHERE indexname LIKE '%_trgm'")))
    assert {"ix_companies_name_trgm", "ix_contacts_full_name_trgm", "ix_leads_title_trgm",
            "ix_companies_inn_trgm"} <= names


# ---------- Лимиты запросов ----------

def test_rate_limit_sliding_window_blocks_burst_on_minute_boundary(monkeypatch):
    from app.core import ratelimit

    now = [6_000_000 * 60 - 0.5]  # за полсекунды до начала новой минуты
    monkeypatch.setattr(ratelimit.time, "time", lambda: now[0])
    assert all(ratelimit.hit("test:boundary", 10)[0] for _ in range(10))
    now[0] += 1  # новая минута: фиксированное окно пропустило бы ещё 10 запросов
    assert ratelimit.hit("test:boundary", 10)[0] is False
    now[0] += 60  # через минуту лимит восстановлен
    assert ratelimit.hit("test:boundary", 10)[0] is True


def test_rate_limit_memory_fallback_splits_limit_between_workers(monkeypatch):
    from app.core import ratelimit

    monkeypatch.setattr(ratelimit, "_redis", lambda: None)
    monkeypatch.setattr(ratelimit.settings, "WEB_WORKERS", 4)
    monkeypatch.setattr(ratelimit.time, "time", lambda: 6_000_000 * 60 + 1.0)
    results = [ratelimit.hit("test:memory", 10)[0] for _ in range(4)]
    assert results == [True, True, True, False]  # 10 / 4 воркера = 3 на процесс


# ---------- Импорт ----------

def test_import_rejects_oversized_file_instead_of_truncating(head):
    from app.api.v1.data import MAX_IMPORT_MB

    big = b"name\n" + b"x" * (MAX_IMPORT_MB * 1024 * 1024)
    r = head.post("/import/companies/preview", files={"file": ("big.csv", big, "text/csv")})
    assert r.status_code == 413


def test_import_single_column_csv(head):
    data = "Наименование\nООО Одна колонка\nООО Вторая\n".encode()
    r = head.post("/import/companies/preview", files={"file": ("one.csv", data, "text/csv")})
    assert r.status_code == 200, r.text
    assert r.json()["total"] == 2


def test_import_broken_xlsx(head):
    r = head.post("/import/companies/preview", files={"file": ("bad.xlsx", b"not a zip", "application/octet-stream")})
    assert r.status_code == 422


# ---------- Срок действия КП ----------

def _sent_proposal(manager) -> tuple[int, str]:
    deal = manager.get("/deals", params={"status": ["open"], "page_size": 1}).json()["items"][0]
    items = [{"name": "Внедрение", "quantity": 1, "price": 100000}]  # у сделки может не быть товаров
    p = manager.post("/proposals", json={"deal_id": deal["id"], "template_id": 1, "items": items}).json()
    r = manager.post(f"/proposals/{p['id']}/send", json={"to": "client@example.com"})
    assert r.status_code == 200, r.text
    return p["id"], r.json()["public_url"].rsplit("/", 1)[1]


def test_expired_proposal_cannot_be_approved(client, manager):
    from app.models import Proposal

    pid, token = _sent_proposal(manager)
    with SessionLocal() as db:
        db.execute(update(Proposal).where(Proposal.id == pid).values(valid_until=date.today() - timedelta(days=2)))
        db.commit()
    assert client.get(f"{API}/public/proposals/{token}").json()["expired"] is True
    r = client.post(f"{API}/public/proposals/{token}/decision", json={"decision": "approved"})
    assert r.status_code == 400 and "истёк" in r.json()["detail"]
    assert manager.get(f"/proposals/{pid}").json()["status"] != "approved"


def test_valid_proposal_last_day_can_be_approved(client, manager):
    from app.models import Proposal

    pid, token = _sent_proposal(manager)
    with SessionLocal() as db:
        db.execute(update(Proposal).where(Proposal.id == pid).values(valid_until=date.today() + timedelta(days=1)))
        db.commit()
    assert client.get(f"{API}/public/proposals/{token}").json()["expired"] is False
    r = client.post(f"{API}/public/proposals/{token}/decision", json={"decision": "approved"})
    assert r.status_code == 200


# ---------- Шифрование полей ----------

def _raw_phone(company_id: int) -> str:
    from app.models import Company

    with SessionLocal() as db:
        return db.scalar(select(type_coerce(Company.phone, String)).where(Company.id == company_id))


def test_field_key_rotation_with_reencrypt(monkeypatch, manager):
    from app.core import security
    from app.reencrypt_fields import reencrypt

    c = manager.post("/companies", json={"name": "ООО «Ротация»", "phone": "+7 (913) 777-88-99"}).json()
    old_fernet = security._fernet
    new_key = Fernet(Fernet.generate_key())
    # шаг 2 инструкции: новый ключ первым, старый — вторым
    monkeypatch.setattr(security, "_fernet", MultiFernet([new_key, *old_fernet._fernets]))
    assert manager.get(f"/companies/{c['id']}").json()["phone"] == "+7 (913) 777-88-99"
    stats = reencrypt()
    assert stats["companies.phone"][1] == 0
    # теперь значение расшифровывается одним новым ключом
    assert new_key.decrypt(_raw_phone(c["id"]).encode()).decode() == "+7 (913) 777-88-99"
    # вернуть данные к ключу тестового окружения
    monkeypatch.setattr(security, "_fernet", MultiFernet([*old_fernet._fernets, new_key]))
    reencrypt()
    monkeypatch.setattr(security, "_fernet", old_fernet)
    assert manager.get(f"/companies/{c['id']}").json()["phone"] == "+7 (913) 777-88-99"


def test_wrong_field_key_is_reported_not_hidden(monkeypatch, client, manager):
    from app.core import security

    c = manager.post("/companies", json={"name": "ООО «Чужой ключ»", "phone": "+7 (913) 123-45-67"}).json()
    monkeypatch.setattr(security, "_fernet", MultiFernet([Fernet(Fernet.generate_key())]))
    monkeypatch.setattr(security, "decrypt_failures", 0)
    phone = manager.get(f"/companies/{c['id']}").json()["phone"]
    assert phone.startswith(security.FERNET_PREFIX)  # шифротекст не подменён пустым значением
    assert client.get("/api/health").json()["encryption"].startswith("error")


@pytest.mark.parametrize("value", ["", None])
def test_empty_encrypted_values_untouched(value):
    from app.core.security import EncryptedString

    t = EncryptedString()
    assert t.process_bind_param(value, None) == value
    assert t.process_result_value(value, None) == value
