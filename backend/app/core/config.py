import logging
from functools import lru_cache
from typing import Annotated

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


DEV_SECRET_KEY = "change-me-in-production-please-32+chars"
DEV_FIELD_KEY = "u0bXj3yXq5rX2mQx9nH3kqL8Vd1c7s0yQm2rT6wZp4E="
DEV_TELEPHONY_SECRET = "telephony-secret"
MIN_SECRET_LENGTH = 32

log = logging.getLogger(__name__)


def is_weak_secret(value: str | None, min_length: int = 16) -> bool:
    """Секрет не задан, слишком короткий или остался заглушкой из .env.example / значением по умолчанию."""
    v = (value or "").strip()
    lowered = v.lower()
    return (
        len(v) < min_length
        or lowered.startswith(("replace-with", "change-me", "changeme"))
        or v in (DEV_SECRET_KEY, DEV_FIELD_KEY, DEV_TELEPHONY_SECRET, "minioadmin")
    )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    APP_NAME: str = "B2B CRM"
    ENV: str = "dev"
    # Значения по умолчанию — только для разработки и тестов; в продуктиве задаются в .env
    SECRET_KEY: str = DEV_SECRET_KEY
    # Ключ Fernet (32 байта base64) для шифрования телефонов в БД. Для смены ключа укажите через запятую
    # «новый,старый» и выполните `python -m app.reencrypt_fields`; после этого старый ключ можно убрать
    FIELD_ENCRYPTION_KEY: str = DEV_FIELD_KEY
    # Ключ «слепого индекса» для поиска по телефонам. Не задан — используется SECRET_KEY (совместимость
    # со старыми установками). Задайте отдельный ключ и выполните `python -m app.rehash_phones`,
    # чтобы смена SECRET_KEY не ломала поиск по телефонам.
    BLIND_INDEX_KEY: str = ""
    TIMEZONE: str = "Europe/Moscow"

    DATABASE_URL: str = "postgresql+psycopg://crm:crm@db:5432/crm"
    REDIS_URL: str = "redis://redis:6379/0"
    # В тестах фоновые задачи выполняются синхронно
    CELERY_ALWAYS_EAGER: bool = False

    ACCESS_TOKEN_MINUTES: int = 15
    REFRESH_TOKEN_DAYS: int = 7
    # Refresh-токен хранится в HttpOnly-cookie. Secure по умолчанию включается, если PUBLIC_BASE_URL — https
    REFRESH_COOKIE_SECURE: bool | None = None
    RATE_LIMIT_PER_MINUTE: int = 100
    LOGIN_RATE_LIMIT_PER_MINUTE: int = 10
    # Число процессов uvicorn (используется и в Dockerfile); нужно для запасного лимита без Redis
    WEB_WORKERS: int = 1
    # Проверка «Я не робот» при входе (ALTCHA: задача решается в браузере, внешних сервисов нет).
    # True — после CAPTCHA_AFTER_FAILURES неудачных попыток вход с этим email требует проверку, а учётная
    # запись не блокируется: иначе любой, кто знает email сотрудника, мог бы закрыть ему вход.
    # False — после 5 неудачных попыток учётная запись блокируется на 15 минут.
    # Проверке нужен HTTPS (Web Crypto API браузера); по обычному HTTP она работает только на localhost.
    LOGIN_CAPTCHA: bool = True
    CAPTCHA_AFTER_FAILURES: int = 3

    # Наблюдаемость (см. app/core/observability.py и docs/deployment.md, «Мониторинг»)
    LOG_FORMAT: str = "text"  # text | json
    LOG_LEVEL: str = "INFO"
    # Токен для GET /api/metrics (Prometheus). Пусто — эндпоинт отключён
    METRICS_TOKEN: str = ""
    # Отправка ошибок в Sentry (или совместимый GlitchTip). Пусто — выключено
    SENTRY_DSN: str = ""
    SENTRY_TRACES_SAMPLE_RATE: float = 0.0

    # Список через запятую: http://a.ru,http://b.ru
    CORS_ORIGINS: Annotated[list[str], NoDecode] = ["http://localhost:5173", "http://localhost:8080"]
    # Внешний адрес системы: используется в письмах, трекинг-пикселе, публичных ссылках
    PUBLIC_BASE_URL: str = "http://localhost:8080"

    STORAGE_BACKEND: str = "s3"  # s3 | local
    LOCAL_STORAGE_PATH: str = "/data/files"
    S3_ENDPOINT_URL: str = "http://minio:9000"
    S3_ACCESS_KEY: str = "minioadmin"
    S3_SECRET_KEY: str = "minioadmin"
    S3_BUCKET: str = "crm-files"
    S3_REGION: str = "us-east-1"

    SMTP_HOST: str = "mailpit"
    SMTP_PORT: int = 1025
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_STARTTLS: bool = False
    SMTP_SSL: bool = False
    MAIL_FROM: str = "CRM <crm@example.com>"

    IMAP_ENABLED: bool = False
    IMAP_HOST: str = ""
    IMAP_PORT: int = 993
    IMAP_USER: str = ""
    IMAP_PASSWORD: str = ""
    IMAP_FOLDER: str = "INBOX"

    TELEGRAM_BOT_TOKEN: str = ""

    TELEPHONY_PROVIDER: str = "mock"  # mock | generic_http
    TELEPHONY_API_URL: str = ""
    TELEPHONY_API_TOKEN: str = ""
    TELEPHONY_WEBHOOK_SECRET: str = DEV_TELEPHONY_SECRET

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def split_origins(cls, v):
        if isinstance(v, str) and not v.startswith("["):
            return [o.strip() for o in v.split(",") if o.strip()]
        return v


    @model_validator(mode="after")
    def forbid_weak_secrets_in_production(self):
        if not self.is_production:
            return self
        errors = []
        if is_weak_secret(self.SECRET_KEY, MIN_SECRET_LENGTH):
            errors.append(f"SECRET_KEY (случайная строка не короче {MIN_SECRET_LENGTH} символов)")
        if DEV_FIELD_KEY in self.field_encryption_keys or not self.field_encryption_keys or not all(
                _is_fernet_key(k) for k in self.field_encryption_keys):
            errors.append("FIELD_ENCRYPTION_KEY (ключ Fernet)")
        if self.BLIND_INDEX_KEY and is_weak_secret(self.BLIND_INDEX_KEY, MIN_SECRET_LENGTH):
            errors.append(f"BLIND_INDEX_KEY (случайная строка не короче {MIN_SECRET_LENGTH} символов)")
        if self.TELEPHONY_PROVIDER != "mock" and is_weak_secret(self.TELEPHONY_WEBHOOK_SECRET):
            errors.append("TELEPHONY_WEBHOOK_SECRET (не короче 16 символов)")
        if errors:
            raise ValueError("В продуктиве задайте собственные значения в .env: " + "; ".join(errors))
        return self

    @property
    def field_encryption_keys(self) -> list[str]:
        """Первый ключ шифрует, остальные — только расшифровывают (ротация ключа)."""
        return [k.strip() for k in self.FIELD_ENCRYPTION_KEY.split(",") if k.strip()]

    @property
    def is_production(self) -> bool:
        return self.ENV == "production"

    @property
    def refresh_cookie_secure(self) -> bool:
        if self.REFRESH_COOKIE_SECURE is not None:
            return self.REFRESH_COOKIE_SECURE
        return self.PUBLIC_BASE_URL.lower().startswith("https://")

    @property
    def captcha_enabled(self) -> bool:
        return self.LOGIN_CAPTCHA

    @property
    def telephony_webhook_enabled(self) -> bool:
        """В продуктиве вебхук АТС не принимает запросы, пока не задан собственный секрет."""
        return not (self.is_production and is_weak_secret(self.TELEPHONY_WEBHOOK_SECRET))

    def warn_about_weak_settings(self) -> None:
        if not self.is_production:
            return
        if is_weak_secret(self.TELEPHONY_WEBHOOK_SECRET):
            log.warning("TELEPHONY_WEBHOOK_SECRET не задан или слабый — вебхук телефонии отключён")
        if self.STORAGE_BACKEND == "s3" and is_weak_secret(self.S3_SECRET_KEY, 12):
            log.warning("S3_SECRET_KEY слабый или оставлен по умолчанию — смените пароль хранилища файлов")
        if self.LOGIN_CAPTCHA and not self.PUBLIC_BASE_URL.lower().startswith("https://"):
            log.warning("PUBLIC_BASE_URL не https: проверка «Я не робот» при входе работает только по HTTPS. "
                        "Включите HTTPS (docs/deployment.md, раздел 3) или задайте LOGIN_CAPTCHA=false")
        if not self.BLIND_INDEX_KEY:
            log.warning("BLIND_INDEX_KEY не задан: индекс телефонов строится на SECRET_KEY. "
                        "Задайте отдельный ключ и выполните python -m app.rehash_phones")


def _is_fernet_key(key: str) -> bool:
    import base64
    import binascii

    try:
        return len(base64.urlsafe_b64decode(key.encode())) == 32
    except (binascii.Error, ValueError):
        return False


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
