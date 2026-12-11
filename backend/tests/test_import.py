"""Сценарии импорта компаний: дубли по ИНН, повторный импорт, ответственные, Excel."""
import io
import json

from openpyxl import Workbook

# Действительные контрольные суммы ИНН (10 знаков)
INN_A = "7736207543"
INN_B = "7710140679"


def _import(api, csv_text: str, **form):
    files = {"file": ("clients.csv", io.BytesIO(csv_text.encode("utf-8")), "text/csv")}
    prev = api.post("/import/companies/preview", files=files).json()
    files = {"file": ("clients.csv", io.BytesIO(csv_text.encode("utf-8")), "text/csv")}
    data = {"mapping": json.dumps(prev["mapping"]), **{k: str(v) for k, v in form.items()}}
    r = api.post("/import/companies", files=files, data=data)
    assert r.status_code == 200, r.text
    return r.json()


def _company_by_inn(api, inn):
    items = api.get("/companies", params={"q": inn}).json()["items"]
    return next(i for i in items if i["inn"] == inn)


CSV = (f"Наименование;ИНН;Сайт;Контакт;Должность\n"
       f"ООО «Повтор»;{INN_A};povtor.ru;Сидоров Сидор;Директор\n")


def test_reimport_skip_and_update_without_duplicate_contacts(head):
    first = _import(head, CSV)
    assert first["created"] == 1 and first["contacts"] == 1
    again = _import(head, CSV)  # по умолчанию — пропуск дублей по ИНН
    assert again["created"] == 0 and again["skipped"] == 1
    changed = CSV.replace("povtor.ru", "povtor-new.ru")
    upd = _import(head, changed, on_duplicate="update")
    assert upd["updated"] == 1 and upd["contacts"] == 0  # контакт уже есть — не дублируется
    company = _company_by_inn(head, INN_A)
    assert company["website"] == "povtor-new.ru"
    contacts = head.get("/contacts", params={"company_id": company["id"]}).json()["items"]
    assert len([c for c in contacts if c["full_name"] == "Сидоров Сидор"]) == 1


def test_duplicate_inn_inside_one_file(head):
    csv_text = (f"Наименование;ИНН\nООО «Дубль-1»;{INN_B}\nООО «Дубль-2»;{INN_B}\n")
    r = _import(head, csv_text)
    assert r["created"] == 1 and r["skipped"] == 1


def test_manager_assignment_by_email_and_default(head, manager2):
    me2 = manager2.get("/auth/me").json()
    csv_text = (f"Наименование;Email ответственного\n"
                f"ООО «Ответственный по email»;{me2['email'].upper()}\n"
                f"ООО «Ответственный по умолчанию»;nobody@example.com\n")
    head_id = head.get("/auth/me").json()["id"]
    r = _import(head, csv_text, default_manager_id=head_id)
    assert r["created"] == 2
    by_name = {i["name"]: i for i in head.get("/companies", params={"q": "Ответственный по"}).json()["items"]}
    assert by_name["ООО «Ответственный по email»"]["manager"]["id"] == me2["id"]
    assert by_name["ООО «Ответственный по умолчанию»"]["manager"]["id"] == head_id


def test_unknown_default_manager_is_rejected(head):
    files = {"file": ("c.csv", io.BytesIO("Наименование\nООО «Х»\n".encode()), "text/csv")}
    r = head.post("/import/companies", files=files,
                  data={"mapping": json.dumps({"Наименование": "name"}), "default_manager_id": "999999"})
    assert r.status_code == 422


def test_import_xlsx(head):
    wb = Workbook()
    ws = wb.active
    ws.append(["Наименование", "Регион", "Статус"])
    ws.append(["ООО «Из Excel»", "Казань", "Активный"])
    ws.append([None, None, None])  # пустая строка пропускается
    buf = io.BytesIO()
    wb.save(buf)
    files = {"file": ("c.xlsx", io.BytesIO(buf.getvalue()), "application/octet-stream")}
    prev = head.post("/import/companies/preview", files=files).json()
    assert prev["total"] == 1
    files = {"file": ("c.xlsx", io.BytesIO(buf.getvalue()), "application/octet-stream")}
    r = head.post("/import/companies", files=files, data={"mapping": json.dumps(prev["mapping"])}).json()
    assert r["created"] == 1
    c = head.get("/companies", params={"q": "Из Excel"}).json()["items"][0]
    assert c["status"] == "active"


def test_manager_cannot_import(manager):
    files = {"file": ("c.csv", io.BytesIO("Наименование\nООО «Х»\n".encode()), "text/csv")}
    assert manager.post("/import/companies/preview", files=files).status_code == 403
