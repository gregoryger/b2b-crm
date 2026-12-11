import hashlib
import hmac
import logging
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
import pyotp
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy import String
from sqlalchemy.types import TypeDecorator

from app.core.config import settings

ALGORITHM = "HS256"


# ---------- Пароли ----------

def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except ValueError:
        return False


# Хэш случайного пароля: проверка «вхолостую» для несуществующего email, чтобы время ответа
# не выдавало, зарегистрирован ли адрес
_DUMMY_HASH = bcrypt.hashpw(secrets.token_bytes(16), bcrypt.gensalt(rounds=12)).decode()


def burn_password_check(password: str) -> None:
    verify_password(password, _DUMMY_HASH)


# ---------- TOTP (2FA) ----------

def totp_match_counter(secret: str, code: str, last_counter: int | None, window: int = 1) -> int | None:
    """Номер 30-секундного интервала, которому соответствует код, или None.

    Код из интервала, который уже использовался (<= last_counter), не принимается — так перехваченный
    или подсмотренный код нельзя предъявить повторно.
    """
    code = (code or "").strip()
    if not secret or not code.isdigit():
        return None
    totp = pyotp.TOTP(secret)
    now = datetime.now(timezone.utc)
    current = totp.timecode(now)
    for offset in range(-window, window + 1):
        counter = current + offset
        if last_counter is not None and counter <= last_counter:
            continue
        if hmac.compare_digest(totp.generate_otp(counter), code):
            return counter
    return None


def validate_password_strength(password: str) -> str | None:
    if len(password) < 8:
        return "Пароль должен быть не короче 8 символов"
    if not re.search(r"[A-Za-zА-Яа-я]", password) or not re.search(r"\d", password):
        return "Пароль должен содержать буквы и цифры"
    return None


def generate_password(length: int = 12) -> str:
    alphabet = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    while True:
        pwd = "".join(secrets.choice(alphabet) for _ in range(length))
        if validate_password_strength(pwd) is None:
            return pwd


# ---------- JWT ----------

def _encode(payload: dict, expires: timedelta) -> str:
    now = datetime.now(timezone.utc)
    payload = {**payload, "iat": now, "exp": now + expires}
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=ALGORITHM)


def password_fingerprint(password_hash: str) -> str:
    """Отпечаток текущего пароля для токенов: после смены или сброса пароля все ранее выданные
    access- и 2FA-токены перестают подходить, даже если их срок ещё не истёк."""
    return hmac.new(settings.SECRET_KEY.encode(), b"pv:" + password_hash.encode(), hashlib.sha256).hexdigest()[:16]


def token_matches_password(payload: dict, password_hash: str) -> bool:
    return hmac.compare_digest(str(payload.get("pv", "")), password_fingerprint(password_hash))


def create_access_token(user_id: int, role: str, password_hash: str) -> str:
    return _encode({"sub": str(user_id), "role": role, "type": "access", "pv": password_fingerprint(password_hash)},
                   timedelta(minutes=settings.ACCESS_TOKEN_MINUTES))


def create_refresh_token(user_id: int) -> tuple[str, str, datetime]:
    jti = uuid.uuid4().hex
    expires = timedelta(days=settings.REFRESH_TOKEN_DAYS)
    token = _encode({"sub": str(user_id), "type": "refresh", "jti": jti}, expires)
    return token, jti, datetime.now(timezone.utc) + expires


def create_2fa_token(user_id: int, password_hash: str) -> str:
    return _encode({"sub": str(user_id), "type": "2fa", "pv": password_fingerprint(password_hash)},
                   timedelta(minutes=5))


def decode_token(token: str, expected_type: str) -> dict:
    payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[ALGORITHM])
    if payload.get("type") != expected_type:
        raise jwt.InvalidTokenError("wrong token type")
    return payload


def random_token(nbytes: int = 24) -> str:
    return secrets.token_urlsafe(nbytes)


# ---------- Шифрование чувствительных полей ----------

log = logging.getLogger(__name__)

# Первый ключ шифрует, все — расшифровывают: так ключ можно сменить без простоя (см. app/reencrypt_fields.py)
_fernet = MultiFernet([Fernet(k.encode()) for k in settings.field_encryption_keys])

# Шифротекст Fernet всегда начинается с байта версии 0x80 — в base64 это «gAAAAA»
FERNET_PREFIX = "gAAAAA"

# Сколько значений не удалось расшифровать с момента запуска процесса (показывается в /api/health)
decrypt_failures = 0


class EncryptedString(TypeDecorator):
    """Строка, хранимая в БД в зашифрованном виде (Fernet / AES-128-CBC + HMAC)."""

    impl = String
    cache_ok = True

    def __init__(self, length: int = 512, **kw):
        super().__init__(length, **kw)

    def process_bind_param(self, value, dialect):
        if value is None or value == "":
            return value
        return _fernet.encrypt(str(value).encode()).decode()

    def process_result_value(self, value, dialect):
        global decrypt_failures
        if value is None or value == "":
            return value
        try:
            return _fernet.decrypt(value.encode()).decode()
        except InvalidToken:
            if not value.startswith(FERNET_PREFIX):
                return value  # значение записано до включения шифрования — хранится как есть
            # Шифротекст, который не подходит ни к одному ключу: скорее всего, сменили FIELD_ENCRYPTION_KEY,
            # не оставив старый ключ. Значение возвращается как есть (не None!), чтобы сохранение формы
            # не затёрло данные, которые ещё можно восстановить старым ключом.
            decrypt_failures += 1
            if decrypt_failures <= 5 or decrypt_failures % 1000 == 0:
                log.error("Не удалось расшифровать поле (всего ошибок: %s). Проверьте FIELD_ENCRYPTION_KEY: "
                          "при смене ключа старый указывается вторым через запятую", decrypt_failures)
            return value


def reencrypt_token(value: str) -> str:
    """Перешифровать значение текущим (первым) ключом; незашифрованное значение — зашифровать."""
    if value.startswith(FERNET_PREFIX):
        return _fernet.rotate(value.encode()).decode()
    return _fernet.encrypt(value.encode()).decode()


def normalize_phone(phone: str | None) -> str | None:
    if not phone:
        return None
    digits = re.sub(r"\D", "", phone)
    if len(digits) == 11 and digits[0] in "78":
        digits = digits[1:]
    return digits or None


def phone_hash(phone: str | None) -> str | None:
    """Слепой индекс: позволяет искать по телефону, не храня его в открытом виде."""
    norm = normalize_phone(phone)
    if not norm:
        return None
    key = settings.BLIND_INDEX_KEY or settings.SECRET_KEY
    return hmac.new(key.encode(), norm.encode(), hashlib.sha256).hexdigest()[:40]
