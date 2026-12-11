"""Расчёт сумм документов: скидки, НДС «в том числе», округление, сумма прописью."""
from decimal import Decimal

import pytest

from app.services.money import amount_in_words, calc_lines, fmt_money, plural


def test_line_totals_discount_and_vat_included():
    r = calc_lines([{"quantity": 3, "price": 1000, "discount_percent": 10},
                    {"quantity": 2, "price": 500}], vat_rate=20)
    assert [ln["total"] for ln in r["lines"]] == [2700.0, 1000.0]
    assert r["total"] == Decimal("3700.00")
    # цены с НДС: НДС «в том числе» = 3700 × 20 / 120
    assert r["vat"] == Decimal("616.67")
    assert [ln["n"] for ln in r["lines"]] == [1, 2]


def test_rounding_half_up_per_line():
    r = calc_lines([{"quantity": 3, "price": 33.335}], vat_rate=0)
    assert r["total"] == Decimal("100.01")  # 100.005 → 100.01, а не банковское 100.00
    assert r["vat"] == Decimal(0)


@pytest.mark.parametrize("vat_rate,expected", [(0, "0"), (10, "10.00"), (20, "18.33"), (5, "5.24")])
def test_vat_rates(vat_rate, expected):
    # 110 с НДС: при 10% НДС = 10, при 20% = 18,33, при 5% = 5,24
    assert calc_lines([{"quantity": 1, "price": 110}], vat_rate)["vat"] == Decimal(expected)


def test_full_discount_and_empty_document():
    assert calc_lines([{"quantity": 5, "price": 999, "discount_percent": 100}], 20)["total"] == Decimal("0.00")
    empty = calc_lines([], 20)
    assert empty["total"] == 0 and empty["vat"] == 0 and empty["lines"] == []


def test_fractional_quantity():
    assert calc_lines([{"quantity": 1.5, "price": 2000}], 20)["total"] == Decimal("3000.00")


@pytest.mark.parametrize("amount,currency,text", [
    (0, "RUB", "Ноль рублей 00 копеек"),
    (1, "RUB", "Один рубль 00 копеек"),
    (11, "RUB", "Одиннадцать рублей 00 копеек"),
    (111.21, "RUB", "Сто одиннадцать рублей 21 копейка"),
    (1000, "RUB", "Одна тысяча рублей 00 копеек"),
    (2001, "RUB", "Две тысячи один рубль 00 копеек"),
    (5_000_000, "RUB", "Пять миллионов рублей 00 копеек"),
    (1_002_003_004.05, "RUB", "Один миллиард два миллиона три тысячи четыре рубля 05 копеек"),
    (1.005, "RUB", "Один рубль 01 копейка"),
    (2.5, "USD", "Два доллара США 50 центов"),
    (21, "EUR", "Двадцать один евро 00 евроцентов"),
    (3, "CNY", "Три юаня 00 фэней"),
])
def test_amount_in_words(amount, currency, text):
    assert amount_in_words(amount, currency) == text


@pytest.mark.parametrize("n,form", [(1, 0), (2, 1), (5, 2), (11, 2), (12, 2), (21, 0), (22, 1), (111, 2), (101, 0)])
def test_plural(n, form):
    forms = ("рубль", "рубля", "рублей")
    assert plural(n, forms) == forms[form]


def test_fmt_money():
    assert fmt_money(1234567.5) == "1 234 567,50 ₽"
    assert fmt_money(None) == "0,00 ₽"
    assert fmt_money(10, "USD") == "10,00 $"


def test_proposal_and_invoice_totals_match_calculation(manager):
    items = [{"name": "Лицензия", "quantity": 3, "price": 1000, "discount_percent": 10},
             {"name": "Внедрение", "quantity": 1, "price": 1000.5}]
    deals = manager.get("/deals", params={"status": ["open"], "page_size": 50}).json()["items"]
    deal = next(d for d in deals if d.get("company"))  # счёт выставляется клиенту — нужна сделка с компанией
    p = manager.post("/proposals", json={"deal_id": deal["id"], "items": items, "vat_rate": 20}).json()
    assert p["total"] == pytest.approx(3700.5)
    r = manager.post("/invoices", json={"deal_id": deal["id"], "items": items, "vat_rate": 20})
    assert r.status_code == 201, r.text
    assert r.json()["amount"] == pytest.approx(3700.5)
