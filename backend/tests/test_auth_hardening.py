"""Регрессионные тесты усиления безопасности: 2FA, сессии, cookie, секреты, логотип, индекс телефонов."""
import time

import pyotp
import pytest
from fastapi.testclient import TestClient

API = "/api/v1"
PASSWORD = "secret123"


def _browser() -> TestClient:
    """Отдельный «браузер» со своими cookie (общий client из conftest делят все тесты)."""
    from app.main import app

    return TestClient(app)


def _create_user(admin, email: str) -> None:
    r = admin.post("/users", json={"email": email, "full_name": "Тест Безопасности", "role": "manager",
                                   "password": PASSWORD})
    assert r.status_code == 201, r.text


def _login(browser: TestClient, email: str, ip: str, password: str = PASSWORD):
    return browser.post(f"{API}/auth/login", json={"email": email, "password": password}, headers={"X-Real-IP": ip})


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _enable_2fa(browser: TestClient, token: str) -> str:
    secret = browser.post(f"{API}/auth/me/2fa/setup", headers=_auth(token), json={"password": PASSWORD}).json()["secret"]
    r = browser.post(f"{API}/auth/me/2fa/enable", headers=_auth(token), json={"code": pyotp.TOTP(secret).now()})
    assert r.status_code == 200, r.text
    return secret


def _next_code(secret: str) -> str:
    return pyotp.TOTP(secret).at(time.time() + 30)


# ---------- 2FA ----------

def test_2fa_setup_cannot_silently_disable_enabled_2fa(admin):
    b = _browser()
    _create_user(admin, "hard-setup@demo.ru")
    token = _login(b, "hard-setup@demo.ru", "10.20.0.1").json()["access_token"]
    _enable_2fa(b, token)
    # «Перенастройка» без кода раньше сбрасывала totp_enabled — теперь запрещена
    assert b.post(f"{API}/auth/me/2fa/setup", headers=_auth(token), json={"password": PASSWORD}).status_code == 400
    assert b.get(f"{API}/auth/me", headers=_auth(token)).json()["totp_enabled"] is True
    r = b.post(f"{API}/auth/me/2fa/disable", headers=_auth(token), json={"code": "000000", "password": PASSWORD})
    assert r.status_code == 400
    r = _login(b, "hard-setup@demo.ru", "10.20.0.2").json()
    assert r["two_factor_required"] is True


def test_2fa_code_cannot_be_replayed(admin):
    b = _browser()
    _create_user(admin, "hard-replay@demo.ru")
    secret = _enable_2fa(b, _login(b, "hard-replay@demo.ru", "10.21.0.1").json()["access_token"])
    code = _next_code(secret)
    first = _login(b, "hard-replay@demo.ru", "10.21.0.2").json()["two_factor_token"]
    assert b.post(f"{API}/auth/2fa", json={"token": first, "code": code}).status_code == 200
    second = _login(b, "hard-replay@demo.ru", "10.21.0.3").json()["two_factor_token"]
    assert b.post(f"{API}/auth/2fa", json={"token": second, "code": code}).status_code == 401


def test_2fa_bruteforce_locks_account(admin):
    b = _browser()
    _create_user(admin, "hard-2fa-lock@demo.ru")
    secret = _enable_2fa(b, _login(b, "hard-2fa-lock@demo.ru", "10.22.0.1").json()["access_token"])
    tfa = _login(b, "hard-2fa-lock@demo.ru", "10.22.0.2").json()["two_factor_token"]
    for i in range(5):  # с разных IP — лимит запросов по IP не помогает
        r = b.post(f"{API}/auth/2fa", json={"token": tfa, "code": "000000"}, headers={"X-Real-IP": f"10.22.1.{i}"})
        assert r.status_code == 401
    r = b.post(f"{API}/auth/2fa", json={"token": tfa, "code": _next_code(secret)},
               headers={"X-Real-IP": "10.22.2.1"})
    assert r.status_code == 423  # даже верный код не принимается, пока учётная запись заблокирована


# ---------- Сессии ----------

def test_password_change_ends_other_sessions(admin):
    laptop, phone = _browser(), _browser()
    _create_user(admin, "hard-pwd@demo.ru")
    laptop_token = _login(laptop, "hard-pwd@demo.ru", "10.23.0.1").json()["access_token"]
    phone_token = _login(phone, "hard-pwd@demo.ru", "10.23.0.2").json()["access_token"]

    r = laptop.post(f"{API}/auth/me/password", headers=_auth(laptop_token),
                    json={"current_password": PASSWORD, "new_password": "newsecret456"})
    assert r.status_code == 200, r.text
    new_token = r.json()["access_token"]

    # второе устройство: и access-, и refresh-токен больше не действуют
    assert phone.get(f"{API}/auth/me", headers=_auth(phone_token)).status_code == 401
    assert phone.post(f"{API}/auth/refresh").status_code == 401
    # старый access-токен текущего устройства тоже недействителен, новый — работает
    assert laptop.get(f"{API}/auth/me", headers=_auth(laptop_token)).status_code == 401
    assert laptop.get(f"{API}/auth/me", headers=_auth(new_token)).status_code == 200
    assert laptop.post(f"{API}/auth/refresh").status_code == 200


def test_refresh_cookie_flags_and_logout(admin):
    b = _browser()
    _create_user(admin, "hard-cookie@demo.ru")
    r = _login(b, "hard-cookie@demo.ru", "10.24.0.1")
    cookie = r.headers["set-cookie"].lower()
    assert "crm_refresh=" in cookie and "httponly" in cookie and "samesite=strict" in cookie
    assert "path=/api/v1/auth" in cookie
    assert b.post(f"{API}/auth/logout").status_code == 200
    assert "crm_refresh" not in b.cookies
    assert b.post(f"{API}/auth/refresh").status_code == 401


def test_legacy_refresh_token_in_body_moves_to_cookie(admin):
    """Пользователи, у которых старая версия интерфейса хранила refresh-токен в localStorage."""
    from app.core.security import create_refresh_token
    from app.db.session import SessionLocal
    from app.models import RefreshToken, User

    _create_user(admin, "hard-legacy@demo.ru")
    with SessionLocal() as db:
        user = db.query(User).filter_by(email="hard-legacy@demo.ru").one()
        token, jti, expires = create_refresh_token(user.id)
        db.add(RefreshToken(user_id=user.id, jti=jti, expires_at=expires))
        db.commit()
    b = _browser()
    r = b.post(f"{API}/auth/refresh", json={"refresh_token": token})
    assert r.status_code == 200 and r.json()["access_token"]
    assert b.cookies.get("crm_refresh")


# ---------- Вход: перечисление учётных записей ----------

def test_lock_response_does_not_reveal_registered_emails(client, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "LOGIN_CAPTCHA", False)  # режим блокировки; с проверкой — test_captcha.py
    codes = []
    for i in range(6):
        r = client.post(f"{API}/auth/login", json={"email": "nobody-here@demo.ru", "password": "bad"},
                        headers={"X-Real-IP": f"10.25.0.{i}"})
        codes.append(r.status_code)
    # несуществующий адрес «блокируется» так же, как настоящая учётная запись
    assert codes[:5] == [401] * 5 and codes[5] == 423


# ---------- Логотип ----------

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def test_logo_type_detected_by_content(admin):
    r = admin.post("/settings/logo", files={"file": ("logo.svg", PNG, "image/svg+xml")})
    assert r.status_code == 200, r.text
    assert r.json()["logo_key"].endswith(".png")
    logo = admin.get("/settings/logo")
    assert logo.headers["content-type"] == "image/png"
    assert "sandbox" in logo.headers["content-security-policy"]


@pytest.mark.parametrize("svg", [
    b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
    b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>',
    b'<svg xmlns="http://www.w3.org/2000/svg"><image href="http://169.254.169.254/latest"/></svg>',
    b'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY x SYSTEM "file:///etc/passwd">]><svg>&x;</svg>',
])
def test_dangerous_svg_logo_rejected(admin, svg):
    assert admin.post("/settings/logo", files={"file": ("logo.svg", svg, "image/svg+xml")}).status_code == 422


def test_safe_svg_logo_accepted(admin):
    svg = (b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
           b'<defs><linearGradient id="g"/></defs><rect fill="url(#g)" width="10" height="10"/></svg>')
    r = admin.post("/settings/logo", files={"file": ("x.png", svg, "image/png")})
    assert r.status_code == 200 and r.json()["logo_key"].endswith(".svg")


# ---------- Секреты и индекс телефонов ----------

def test_production_rejects_placeholder_secrets():
    from cryptography.fernet import Fernet

    from app.core.config import Settings

    good = {"ENV": "production", "SECRET_KEY": "x" * 48, "FIELD_ENCRYPTION_KEY": Fernet.generate_key().decode()}
    Settings(_env_file=None, **good)
    for bad in ({"SECRET_KEY": "replace-with-long-random-string"}, {"SECRET_KEY": "short"},
                {"FIELD_ENCRYPTION_KEY": "replace-with-fernet-key"},
                {"BLIND_INDEX_KEY": "change-me"},
                {"TELEPHONY_PROVIDER": "generic_http", "TELEPHONY_WEBHOOK_SECRET": "change-me-telephony"}):
        with pytest.raises(ValueError):
            Settings(_env_file=None, **{**good, **bad})
    weak_hook = Settings(_env_file=None, **good, TELEPHONY_WEBHOOK_SECRET="change-me-telephony")
    assert weak_hook.telephony_webhook_enabled is False


def test_phone_index_uses_separate_key(monkeypatch, manager):
    from app.core import security
    from app.rehash_phones import rehash

    c = manager.post("/companies", json={"name": "ООО «Индекс»", "phone": "+7 (913) 111-22-33"}).json()
    old = security.phone_hash("89131112233")
    monkeypatch.setattr(security.settings, "BLIND_INDEX_KEY", "k" * 40)
    assert security.phone_hash("89131112233") != old
    rehash()
    found = manager.get("/companies", params={"q": "+7 913 111 22 33"}).json()["items"]
    assert any(i["id"] == c["id"] for i in found)
    monkeypatch.undo()
    rehash()  # вернуть индексы к ключу по умолчанию для остальных тестов


def test_2fa_changes_require_password(admin):
    """Украденной сессии недостаточно, чтобы включить 2FA (и заблокировать владельца) или отключить её."""
    b = _browser()
    _create_user(admin, "hard-2fa-pwd@demo.ru")
    token = _login(b, "hard-2fa-pwd@demo.ru", "10.26.0.1").json()["access_token"]
    assert b.post(f"{API}/auth/me/2fa/setup", headers=_auth(token), json={}).status_code == 422
    assert b.post(f"{API}/auth/me/2fa/setup", headers=_auth(token), json={"password": "wrong"}).status_code == 400
    secret = _enable_2fa(b, token)
    code = _next_code(secret)
    r = b.post(f"{API}/auth/me/2fa/disable", headers=_auth(token), json={"code": code, "password": "wrong"})
    assert r.status_code == 400 and r.json()["detail"] == "Неверный пароль"
    assert b.get(f"{API}/auth/me", headers=_auth(token)).json()["totp_enabled"] is True
    r = b.post(f"{API}/auth/me/2fa/disable", headers=_auth(token), json={"code": code, "password": PASSWORD})
    assert r.status_code == 200
    assert b.get(f"{API}/auth/me", headers=_auth(token)).json()["totp_enabled"] is False


def test_password_guessing_via_2fa_setup_locks_account(admin):
    b = _browser()
    _create_user(admin, "hard-2fa-guess@demo.ru")
    token = _login(b, "hard-2fa-guess@demo.ru", "10.27.0.1").json()["access_token"]
    for _ in range(5):
        b.post(f"{API}/auth/me/2fa/setup", headers=_auth(token), json={"password": "guess"})
    r = b.post(f"{API}/auth/me/2fa/setup", headers=_auth(token), json={"password": PASSWORD})
    assert r.status_code == 423
