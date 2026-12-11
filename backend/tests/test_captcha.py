"""Капча при входе: вместо блокировки учётной записи после неудачных попыток требуется Yandex SmartCaptcha."""
import httpx
import pytest

from app.core.config import settings
from app.services import captcha
from tests.test_auth_hardening import API, PASSWORD, _browser, _create_user, _login

GOOD_TOKEN = "good-captcha-token"


@pytest.fixture
def captcha_on(monkeypatch):
    monkeypatch.setattr(settings, "SMARTCAPTCHA_SITE_KEY", "site-key-123")
    monkeypatch.setattr(settings, "SMARTCAPTCHA_SERVER_KEY", "server-key-456")
    monkeypatch.setattr(settings, "CAPTCHA_AFTER_FAILURES", 3)
    checked = []

    def fake_verify(token, ip):
        checked.append((token, ip))
        return token == GOOD_TOKEN

    monkeypatch.setattr(captcha, "verify", fake_verify)
    return checked


def _login_captcha(b, email, ip, password=PASSWORD, token=None):
    return b.post(f"{API}/auth/login", json={"email": email, "password": password, "captcha_token": token},
                  headers={"X-Real-IP": ip})


def test_failures_require_captcha_instead_of_lock(admin, captcha_on):
    email = "captcha-user@demo.ru"
    _create_user(admin, email)
    b = _browser()
    r1 = _login(b, email, "10.40.0.1", "wrong-1")
    r2 = _login(b, email, "10.40.0.2", "wrong-2")
    assert r1.status_code == r2.status_code == 401 and "captcha_required" not in r2.json()
    r3 = _login(b, email, "10.40.0.3", "wrong-3")
    assert r3.status_code == 401
    assert r3.json()["captcha_required"] is True and r3.json()["captcha_site_key"] == "site-key-123"

    # Дальше — даже верный пароль не проверяется без капчи
    r = _login(b, email, "10.40.0.4")
    assert r.status_code == 428 and r.json()["captcha_required"] is True
    r = _login_captcha(b, email, "10.40.0.5", token="forged")
    assert r.status_code == 428
    # Много неудачных попыток с капчей не блокируют учётную запись
    for i in range(6):
        r = _login_captcha(b, email, f"10.40.1.{i}", password="wrong", token=GOOD_TOKEN)
        assert r.status_code == 401 and r.json()["captcha_required"] is True
    r = _login_captcha(b, email, "10.40.0.6", token=GOOD_TOKEN)
    assert r.status_code == 200, r.text
    assert ("good-captcha-token", "10.40.0.6") in captcha_on

    # Успешный вход сбрасывает счётчик: следующий вход снова без капчи
    assert _login(b, email, "10.40.0.7").status_code == 200


def test_unknown_email_behaves_like_existing(captcha_on):
    b = _browser()
    codes = [_login(b, "nobody-captcha@demo.ru", f"10.41.0.{i}", "x").status_code for i in range(4)]
    assert codes == [401, 401, 401, 428]  # не 423 и не «пользователь не найден»
    r = _login_captcha(b, "nobody-captcha@demo.ru", "10.41.1.1", password="x", token=GOOD_TOKEN)
    assert r.status_code == 401 and r.json()["captcha_required"] is True


def test_without_captcha_lock_still_works(admin):
    assert not settings.captcha_enabled
    email = "nocaptcha-lock@demo.ru"
    _create_user(admin, email)
    b = _browser()
    codes = [_login(b, email, f"10.42.0.{i}", "wrong").status_code for i in range(6)]
    assert codes == [401] * 5 + [423]


def test_2fa_lock_still_applies_with_captcha(admin, captcha_on):
    from tests.test_auth_hardening import _enable_2fa

    email = "captcha-2fa@demo.ru"
    _create_user(admin, email)
    b = _browser()
    token = _login(b, email, "10.43.0.1").json()["access_token"]
    _enable_2fa(b, token)
    tfa = _login(b, email, "10.43.0.2").json()["two_factor_token"]
    for i in range(5):
        b.post(f"{API}/auth/2fa", json={"token": tfa, "code": "000000"}, headers={"X-Real-IP": f"10.43.1.{i}"})
    assert _login(b, email, "10.43.0.3").status_code == 423


class _Resp:
    def __init__(self, status_code, data):
        self.status_code, self._data = status_code, data

    def json(self):
        if isinstance(self._data, Exception):
            raise self._data
        return self._data


@pytest.mark.parametrize("result,ok", [
    (_Resp(200, {"status": "ok", "message": "", "host": "crm.example.ru"}), True),
    (_Resp(200, {"status": "failed", "message": ""}), False),
    (_Resp(200, {"status": "failed", "message": "Invalid or expired Token."}), False),
    (_Resp(500, {}), False),
    (_Resp(200, ValueError("not json")), False),
    (httpx.ConnectTimeout("timeout"), False),
])
def test_verify_handles_service_responses(monkeypatch, result, ok):
    monkeypatch.setattr(settings, "SMARTCAPTCHA_SITE_KEY", "site-key-123")
    monkeypatch.setattr(settings, "SMARTCAPTCHA_SERVER_KEY", "server-key-456")
    sent = {}

    def fake_post(url, data, timeout):
        sent.update(url=url, data=data)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(captcha.httpx, "post", fake_post)
    assert captcha.verify("tok", "1.2.3.4") is ok
    assert sent["url"] == "https://smartcaptcha.cloud.yandex.ru/validate"
    assert sent["data"] == {"secret": "server-key-456", "token": "tok", "ip": "1.2.3.4"}


def test_verify_without_token_or_keys(monkeypatch):
    monkeypatch.setattr(captcha.httpx, "post", lambda *a, **k: pytest.fail("сервис не должен вызываться"))
    assert captcha.verify("tok", "1.2.3.4") is False  # ключи не заданы
    monkeypatch.setattr(settings, "SMARTCAPTCHA_SITE_KEY", "a")
    monkeypatch.setattr(settings, "SMARTCAPTCHA_SERVER_KEY", "b")
    assert captcha.verify("", "1.2.3.4") is False


def test_production_requires_both_captcha_keys():
    from cryptography.fernet import Fernet

    from app.core.config import Settings

    good = {"ENV": "production", "SECRET_KEY": "x" * 48, "FIELD_ENCRYPTION_KEY": Fernet.generate_key().decode()}
    assert Settings(_env_file=None, **good, SMARTCAPTCHA_SITE_KEY="a", SMARTCAPTCHA_SERVER_KEY="b").captcha_enabled
    with pytest.raises(ValueError):
        Settings(_env_file=None, **good, SMARTCAPTCHA_SITE_KEY="a")
