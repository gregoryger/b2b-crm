"""Проверка капчи Yandex SmartCaptcha на сервере.

Токен виджета одноразовый и живёт 5 минут. Документация: https://yandex.cloud/ru/docs/smartcaptcha/concepts/validation
"""
import logging

import httpx

from app.core.config import settings

log = logging.getLogger("crm.captcha")

VALIDATE_URL = "https://smartcaptcha.cloud.yandex.ru/validate"


def verify(token: str | None, ip: str) -> bool:
    """True — проверка пройдена.

    Если сервис капчи недоступен, вход с капчей не пропускается (Яндекс для публичных форм советует
    обратное, но здесь капча заменяет блокировку учётной записи после подбора пароля). Пользователь
    без неудачных попыток капчу не видит, поэтому сбой сервиса затрагивает только тех, кто ошибся паролем.
    """
    if not token or not settings.captcha_enabled:
        return False
    try:
        r = httpx.post(VALIDATE_URL, data={"secret": settings.SMARTCAPTCHA_SERVER_KEY, "token": token, "ip": ip},
                       timeout=5)
    except httpx.HTTPError as exc:
        log.warning("SmartCaptcha недоступна: %s", exc)
        return False
    if r.status_code != 200:
        log.warning("SmartCaptcha ответила %s", r.status_code)
        return False
    try:
        data = r.json()
    except ValueError:
        log.warning("SmartCaptcha: ответ не JSON")
        return False
    if data.get("status") != "ok":
        if data.get("message"):  # ошибка запроса (неверный ключ сервера, истёкший токен) — для диагностики
            log.info("SmartCaptcha: %s", data["message"])
        return False
    return True
