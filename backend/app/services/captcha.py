"""Проверка «Я не робот» при входе — ALTCHA (https://altcha.org).

Браузер решает задачу proof-of-work (PBKDF2) в Web Worker; сервер проверяет решение подписью HMAC.
Нет внешних сервисов, cookie и сбора данных о пользователе — подходит для GDPR без согласия на cookie.

Задача привязана к email (нельзя решить лёгкую задачу для чужого адреса и подставить её), живёт 10 минут
и принимается один раз. Сложность растёт с каждой новой ошибкой: подбор пароля становится всё дороже,
а сотрудник, один раз ошибившийся, ждёт секунду-две.
"""
import hashlib
import hmac
import secrets
import time

import altcha

from app.core.config import settings

ALGORITHM = "PBKDF2/SHA-256"
COST = 5_000            # итераций PBKDF2 на одну пробу (~1 мс)
BASE_COUNTER = 1_000    # первая проверка: 1–2 тыс. проб, на обычном компьютере около секунды
MAX_LEVEL = 4           # каждая следующая ошибка удваивает работу, но не больше чем в 16 раз
TTL_SECONDS = 600
MAX_PAYLOAD = 8192


def _secret(purpose: str) -> str:
    return hmac.new(settings.SECRET_KEY.encode(), f"altcha:{purpose}".encode(), hashlib.sha256).hexdigest()


def _login_tag(email: str) -> str:
    return hmac.new(_secret("login").encode(), email.encode(), hashlib.sha256).hexdigest()[:32]


def new_challenge(email: str, failures: int) -> dict:
    level = min(max(failures - settings.CAPTCHA_AFTER_FAILURES, 0), MAX_LEVEL)
    span = BASE_COUNTER * 2**level
    challenge = altcha.create_challenge(
        ALGORITHM, COST,
        counter=span + secrets.randbelow(span),
        expires_at=int(time.time()) + TTL_SECONDS,
        data={"login": _login_tag(email)},
        hmac_secret=_secret("challenge"),
        hmac_key_secret=_secret("key"),
    )
    return challenge.to_dict()


def verify(payload: str | None, email: str) -> bool:
    if not payload or len(payload) > MAX_PAYLOAD:
        return False
    try:
        parsed = altcha.Payload.from_base64(payload)
    except (ValueError, KeyError, TypeError, AttributeError):
        return False
    result = altcha.verify_solution(parsed, _secret("challenge"), hmac_key_secret=_secret("key"))
    if not result.verified:
        return False
    data = parsed.challenge.parameters.data
    if not isinstance(data, dict) or not hmac.compare_digest(str(data.get("login", "")), _login_tag(email)):
        return False
    # Одно решение — одна попытка входа
    from app.core.ratelimit import counter_incr

    return counter_incr("altcha:used:" + str(parsed.challenge.signature), TTL_SECONDS) == 1
