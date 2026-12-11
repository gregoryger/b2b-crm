"""Проверка «Я не робот» (ALTCHA) при входе: вместо блокировки учётной записи после неудачных попыток."""
import altcha
import pytest

from app.core.config import settings
from app.services import captcha
from tests.test_auth_hardening import API, PASSWORD, _browser, _create_user, _login


@pytest.fixture(autouse=True)
def easy_challenges(monkeypatch):
    """Настоящие задачи ALTCHA, но лёгкие, чтобы тесты шли быстро."""
    monkeypatch.setattr(captcha, "BASE_COUNTER", 3)
    monkeypatch.setattr(captcha, "COST", 10)


def _solve(challenge: dict) -> str:
    ch = altcha.Challenge.from_dict(challenge)
    solution = altcha.solve_challenge(ch, timeout=10)
    assert solution is not None
    return altcha.Payload(ch, solution).to_base64()


def _login_captcha(b, email, ip, password=PASSWORD, token=None):
    return b.post(f"{API}/auth/login", json={"email": email, "password": password, "captcha_token": token},
                  headers={"X-Real-IP": ip})


def test_failures_require_captcha_instead_of_lock(admin):
    email = "captcha-user@demo.ru"
    _create_user(admin, email)
    b = _browser()
    r1 = _login(b, email, "10.40.0.1", "wrong-1")
    r2 = _login(b, email, "10.40.0.2", "wrong-2")
    assert r1.status_code == r2.status_code == 401 and "captcha_required" not in r2.json()
    r3 = _login(b, email, "10.40.0.3", "wrong-3")
    assert r3.status_code == 401 and r3.json()["captcha_required"] is True
    challenge = r3.json()["captcha_challenge"]
    assert challenge["parameters"]["algorithm"] == "PBKDF2/SHA-256" and challenge["signature"]

    # Без решения даже верный пароль не проверяется
    r = _login(b, email, "10.40.0.4")
    assert r.status_code == 428 and r.json()["captcha_required"] is True
    assert _login_captcha(b, email, "10.40.0.5", token="not-a-payload").status_code == 428

    # Много неудачных попыток с решённой задачей не блокируют учётную запись
    for i in range(6):
        r = _login_captcha(b, email, f"10.40.1.{i}", password="wrong", token=_solve(challenge))
        assert r.status_code == 401 and r.json()["captcha_required"] is True
        challenge = r.json()["captcha_challenge"]
    r = _login_captcha(b, email, "10.40.0.6", token=_solve(challenge))
    assert r.status_code == 200, r.text

    # Успешный вход сбрасывает счётчик: следующий вход снова без проверки
    assert _login(b, email, "10.40.0.7").status_code == 200


def test_solution_is_single_use_and_bound_to_email(admin):
    email = "captcha-replay@demo.ru"
    _create_user(admin, email)
    b = _browser()
    for i in range(3):
        r = _login(b, email, f"10.44.0.{i}", "wrong")
    payload = _solve(r.json()["captcha_challenge"])
    assert _login_captcha(b, email, "10.44.1.1", password="wrong", token=payload).status_code == 401
    # Повтор того же решения
    assert _login_captcha(b, email, "10.44.1.2", token=payload).status_code == 428

    # Решение задачи, выданной для другого адреса, не подходит
    other = [_login(b, "captcha-other@demo.ru", f"10.44.2.{i}", "x") for i in range(3)][-1]
    foreign = _solve(other.json()["captcha_challenge"])
    assert _login_captcha(b, email, "10.44.1.3", token=foreign).status_code == 428


def test_tampered_or_expired_challenge_rejected(monkeypatch):
    import base64
    import json

    email = "tamper@demo.ru"
    ch = captcha.new_challenge(email, 3)
    ch["parameters"]["keyPrefix"] = "00"  # облегчить задачу, не зная секрета, нельзя
    ch["parameters"].pop("keySignature")
    assert captcha.verify(_solve(ch), email) is False

    payload = json.loads(base64.b64decode(_solve(captcha.new_challenge(email, 3))))
    payload["challenge"]["parameters"]["expiresAt"] += 3600  # продлить срок тоже нельзя
    assert captcha.verify(base64.b64encode(json.dumps(payload).encode()).decode(), email) is False

    monkeypatch.setattr(captcha, "TTL_SECONDS", -1)
    assert captcha.verify(_solve(captcha.new_challenge(email, 3)), email) is False


def test_difficulty_grows_with_failures():
    def counter(failures):
        ch = altcha.Challenge.from_dict(captcha.new_challenge("grow@demo.ru", failures))
        return altcha.solve_challenge(ch, timeout=10).counter

    assert counter(3) < 6
    assert 3 * 16 <= counter(20) < 3 * 32  # рост ограничен MAX_LEVEL


def test_unknown_email_behaves_like_existing():
    b = _browser()
    codes = [_login(b, "nobody-captcha@demo.ru", f"10.41.0.{i}", "x").status_code for i in range(4)]
    assert codes == [401, 401, 401, 428]  # не 423 и не «пользователь не найден»


def test_without_captcha_lock_still_works(admin, monkeypatch):
    monkeypatch.setattr(settings, "LOGIN_CAPTCHA", False)
    email = "nocaptcha-lock@demo.ru"
    _create_user(admin, email)
    b = _browser()
    codes = [_login(b, email, f"10.42.0.{i}", "wrong").status_code for i in range(6)]
    assert codes == [401] * 5 + [423]


def test_2fa_lock_still_applies_with_captcha(admin):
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


# "eyJjaGFsbGVuZ2UiOm51bGwsInNvbHV0aW9uIjpudWxsLCJ0ZXN0Ijp0cnVlfQ==" — «тестовый» ответ виджета (test: true)
@pytest.mark.parametrize("payload", [None, "", "x" * 9000, "bm90IGpzb24=", "e30=",
                                     "eyJjaGFsbGVuZ2UiOm51bGwsInNvbHV0aW9uIjpudWxsLCJ0ZXN0Ijp0cnVlfQ=="])
def test_verify_rejects_garbage(payload):
    assert captcha.verify(payload, "a@b.c") is False
