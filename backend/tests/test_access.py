"""Разграничение доступа: менеджер не видит и не меняет чужие данные — ни напрямую, ни через связанные объекты.

Объекты создаёт менеджер manager2 (kozlova@demo.ru), «чужой» для них — manager (petrov@demo.ru).
Чужой объект должен давать 404 (или 403, если у роли нет права на действие вообще), а не 200/201.
"""
import io
from datetime import datetime, timedelta, timezone

import pytest

DENIED = (403, 404)
MARK = "Доступ-Тест-Чужое"


@pytest.fixture(scope="module")
def theirs(manager2, head):
    """Набор объектов, принадлежащих manager2."""
    me2 = manager2.get("/auth/me").json()

    def ok(r):
        assert r.status_code in (200, 201), r.text
        return r.json()

    company = ok(manager2.post("/companies", json={"name": f"ООО «{MARK}»"}))
    contact = ok(manager2.post("/contacts", json={"company_id": company["id"], "last_name": MARK, "first_name": "Ольга"}))
    deal = ok(manager2.post("/deals", json={"title": f"{MARK} сделка", "company_id": company["id"], "amount": 1000}))
    task = ok(manager2.post("/tasks", json={"title": f"{MARK} задача", "deal_id": deal["id"],
                                            "due_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()}))
    items = [{"name": "Услуга", "quantity": 1, "price": 1000}]
    proposal = ok(manager2.post("/proposals", json={"deal_id": deal["id"], "title": f"{MARK} КП", "items": items}))
    invoice = ok(manager2.post("/invoices", json={"deal_id": deal["id"], "items": items}))
    file = ok(manager2.post("/files", data={"deal_id": str(deal["id"])},
                            files={"file": ("договор.txt", io.BytesIO(b"secret"), "text/plain")}))
    lead = ok(head.post("/leads", json={"title": f"{MARK} лид", "assigned_to": me2["id"]}))
    return {"company": company["id"], "contact": contact["id"], "deal": deal["id"], "task": task["id"],
            "proposal": proposal["id"], "invoice": invoice["id"], "file": file["id"], "lead": lead["id"]}


READS = [
    "/companies/{company}", "/contacts/{contact}", "/deals/{deal}", "/tasks/{task}", "/leads/{lead}",
    "/proposals/{proposal}", "/proposals/{proposal}/pdf", "/invoices/{invoice}", "/invoices/{invoice}/pdf",
    "/files/{file}/download", "/files?company_id={company}", "/files?deal_id={deal}",
    "/activities?company_id={company}", "/activities?deal_id={deal}",
]


@pytest.mark.parametrize("url", READS)
def test_manager_cannot_read_foreign_objects(manager, theirs, url):
    assert manager.get(url.format(**theirs)).status_code in DENIED


UPDATES = [
    ("/companies/{company}", {"name": "Взлом"}), ("/contacts/{contact}", {"position": "Взлом"}),
    ("/deals/{deal}", {"title": "Взлом"}), ("/tasks/{task}", {"title": "Взлом"}), ("/leads/{lead}", {"title": "Взлом"}),
    ("/proposals/{proposal}", {"title": "Взлом"}), ("/invoices/{invoice}", {"comment": "Взлом"}),
]


@pytest.mark.parametrize("url,body", UPDATES)
def test_manager_cannot_modify_foreign_objects(manager, manager2, theirs, url, body):
    path = url.format(**theirs)
    assert manager.patch(path, json=body).status_code in DENIED
    after = manager2.get(path).json() if not path.startswith("/leads") else None
    if after is not None:
        assert "Взлом" not in str(after)


@pytest.mark.parametrize("url", ["/companies/{company}", "/contacts/{contact}", "/deals/{deal}", "/tasks/{task}",
                                 "/proposals/{proposal}", "/files/{file}", "/leads/{lead}"])
def test_manager_cannot_delete_foreign_objects(manager, theirs, url):
    assert manager.delete(url.format(**theirs)).status_code in DENIED


def _links(t):
    due = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    items = [{"name": "Услуга", "quantity": 1, "price": 1}]
    return [
        ("/contacts", {"company_id": t["company"], "last_name": "Чужой", "first_name": "Контакт"}),
        ("/deals", {"title": "Сделка на чужую компанию", "company_id": t["company"]}),
        ("/tasks", {"title": "Задача по чужой сделке", "deal_id": t["deal"], "due_at": due}),
        ("/tasks", {"title": "Задача по чужой компании", "company_id": t["company"], "due_at": due}),
        ("/activities", {"body": "Заметка в чужой ленте", "company_id": t["company"]}),
        ("/activities", {"body": "Заметка в чужой сделке", "deal_id": t["deal"]}),
        ("/proposals", {"deal_id": t["deal"], "items": items}),
        ("/invoices", {"deal_id": t["deal"], "items": items}),
        ("/acts", {"invoice_id": t["invoice"]}),
        ("/invoices/{invoice}/payments".format(**t), {"amount": 1, "paid_at": datetime.now().date().isoformat()}),
    ]


LINK_NAMES = ["contact→company", "deal→company", "task→deal", "task→company", "note→company", "note→deal",
              "proposal→deal", "invoice→deal", "act→invoice", "payment→invoice"]


@pytest.mark.parametrize("idx", range(len(LINK_NAMES)), ids=LINK_NAMES)
def test_manager_cannot_attach_to_foreign_objects(manager, theirs, idx):
    url, body = _links(theirs)[idx]
    r = manager.post(url, json=body)
    assert r.status_code in DENIED + (422,), f"{url}: {r.status_code} {r.text}"


def test_manager_cannot_upload_file_to_foreign_deal(manager, theirs):
    r = manager.post("/files", data={"deal_id": str(theirs["deal"])},
                     files={"file": ("x.txt", io.BytesIO(b"x"), "text/plain")})
    assert r.status_code in DENIED


@pytest.mark.parametrize("url", ["/companies", "/contacts", "/deals", "/proposals", "/invoices", "/leads", "/tasks"])
def test_foreign_objects_absent_from_lists(manager, head, theirs, url):
    params = {"q": MARK, "page_size": 200} if url != "/tasks" else {"page_size": 200}
    mine = manager.get(url, params=params)
    assert mine.status_code == 200
    body = mine.json()
    items = body["items"] if isinstance(body, dict) else body
    assert not any(MARK in str(i) for i in items), url
    # руководитель видит всё
    if url not in ("/tasks",):
        assert any(MARK in str(i) for i in head.get(url, params=params).json()["items"]), url


def test_global_search_does_not_leak(manager, head, theirs):
    hits = manager.get("/search", params={"q": MARK}).json()
    assert not any(MARK in str(v) for v in hits.values())
    assert any(MARK in str(v) for v in head.get("/search", params={"q": MARK}).json().values())


@pytest.mark.parametrize("url", ["/deals", "/invoices", "/proposals"])
def test_marketer_has_no_access_to_deals_and_money(marketer, url):
    assert marketer.get(url).status_code == 403


@pytest.mark.parametrize("method,url", [("get", "/users"), ("get", "/audit"), ("get", "/export/companies"),
                                        ("get", "/api-keys")])
def test_manager_has_no_admin_access(manager, method, url):
    assert getattr(manager, method)(url).status_code == 403


def test_1c_export_contains_only_own_documents(manager, head, theirs):
    """Раньше менеджер выгружал в 1С счета и акты всех клиентов компании (с банковскими реквизитами)
    и помечал их выгруженными — бухгалтер потом не получал их в своей выгрузке."""
    from datetime import date

    inv = head.get(f"/invoices/{theirs['invoice']}").json()
    params = {"date_from": (date.today() - timedelta(days=1)).isoformat(),
              "date_to": (date.today() + timedelta(days=1)).isoformat(), "only_new": "true"}
    xml = manager.get("/integrations/1c/export", params=params)
    assert xml.status_code == 200
    assert inv["number"] not in xml.text and MARK not in xml.text
    # чужой счёт остался невыгруженным — руководитель получит его
    assert inv["number"] in head.get("/integrations/1c/export", params=params).text
