import hashlib
from datetime import timedelta

import jwt
import pyotp
from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.api.deps import client_ip, get_current_user
from app.core.config import settings
from app.core.permissions import permissions_for
from app.core.security import (
    burn_password_check,
    create_2fa_token,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    random_token,
    token_matches_password,
    totp_match_counter,
    validate_password_strength,
    verify_password,
)
from app.db.base import utcnow
from app.db.session import get_db
from app.models import RefreshToken, User
from app.schemas.users import (
    LoginIn,
    MeOut,
    PasswordChange,
    PasswordChanged,
    ProfileUpdate,
    RefreshIn,
    TokenOut,
    TotpCodeIn,
    TotpDisableIn,
    TotpSetupIn,
    TotpSetupOut,
    TwoFactorIn,
)
from app.services import captcha, telegram
from app.services.journal import audit

router = APIRouter(prefix="/auth", tags=["Аутентификация"])

MAX_FAILED = 5
LOCK_MINUTES = 15
LOCKED_MESSAGE = "Слишком много неудачных попыток. Учётная запись временно заблокирована на 15 минут"

# Refresh-токен живёт только в HttpOnly-cookie: JavaScript страницы (а значит, и XSS) его не видит
REFRESH_COOKIE = "crm_refresh"
REFRESH_COOKIE_PATH = "/api/v1/auth"


def _set_refresh_cookie(response: Response, token: str) -> None:
    response.set_cookie(REFRESH_COOKIE, token, max_age=settings.REFRESH_TOKEN_DAYS * 86400, path=REFRESH_COOKIE_PATH,
                        httponly=True, secure=settings.refresh_cookie_secure, samesite="strict")


def _clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(REFRESH_COOKIE, path=REFRESH_COOKIE_PATH, httponly=True,
                           secure=settings.refresh_cookie_secure, samesite="strict")


def _issue_tokens(db: Session, user: User, request: Request, response: Response) -> TokenOut:
    refresh, jti, expires = create_refresh_token(user.id)
    db.add(RefreshToken(user_id=user.id, jti=jti, expires_at=expires,
                        user_agent=(request.headers.get("user-agent") or "")[:500], ip=client_ip(request)))
    user.last_login = utcnow()
    user.failed_logins = 0
    user.locked_until = None
    _set_refresh_cookie(response, refresh)
    return TokenOut(access_token=create_access_token(user.id, user.role, user.password_hash))


def _revoke_all_sessions(db: Session, user_id: int) -> None:
    db.execute(update(RefreshToken).where(RefreshToken.user_id == user_id, RefreshToken.revoked.is_(False))
               .values(revoked=True))


def drop_all_sessions(db: Session, user_id: int) -> None:
    """Завершить все сессии после смены или сброса пароля.

    Токены удаляются, а не помечаются отозванными: другое устройство, предъявив старый токен, получит
    обычный отказ, а не сработает защита от кражи, которая отозвала бы и новую сессию.
    """
    db.execute(delete(RefreshToken).where(RefreshToken.user_id == user_id))


def _register_failure(user: User) -> None:
    user.failed_logins += 1
    if user.failed_logins >= MAX_FAILED:
        user.locked_until = utcnow() + timedelta(minutes=LOCK_MINUTES)


def _is_locked(user: User) -> bool:
    return bool(user.locked_until and user.locked_until > utcnow())


# Неудачные попытки по email (в Redis, одинаково для существующих и несуществующих адресов).
# Без капчи: неизвестные email «блокируются» так же, как настоящие учётные записи — иначе по ответу 423
# можно было бы узнать, какие адреса зарегистрированы. С капчей: по этому счётчику требуется капча.
def _fail_key(email: str) -> str:
    return "authfail:" + hashlib.sha256(email.encode()).hexdigest()[:32]


def _fail_count(email: str) -> int:
    from app.core.ratelimit import counter_get

    return counter_get(_fail_key(email))


def _fail_incr(email: str) -> int:
    from app.core.ratelimit import counter_incr

    return counter_incr(_fail_key(email), LOCK_MINUTES * 60)


def _fail_reset(email: str) -> None:
    from app.core.ratelimit import counter_reset

    counter_reset(_fail_key(email))


BAD_CREDENTIALS = "Неверный email или пароль"
CAPTCHA_REQUIRED = "Подтвердите, что вы не робот"
CAPTCHA_FAILED = "Проверка «Я не робот» не пройдена или устарела. Попробуйте ещё раз"


def _captcha_error(status_code: int, detail: str, email: str, failures: int) -> JSONResponse:
    """Ответ с новой задачей ALTCHA: интерфейс показывает проверку и решает задачу."""
    return JSONResponse({"detail": detail, "captcha_required": True,
                         "captcha_challenge": captcha.new_challenge(email, failures)}, status_code=status_code)


def _bad_credentials_with_captcha(email: str) -> JSONResponse:
    """401 и, если попыток уже много, сразу задача для следующей попытки."""
    failures = _fail_incr(email)
    if failures >= settings.CAPTCHA_AFTER_FAILURES:
        return _captcha_error(status.HTTP_401_UNAUTHORIZED, BAD_CREDENTIALS, email, failures)
    return JSONResponse({"detail": BAD_CREDENTIALS}, status_code=status.HTTP_401_UNAUTHORIZED)


@router.post("/login", response_model=TokenOut, summary="Вход по email и паролю",
             responses={428: {"description": "Нужна проверка «Я не робот»: решите captcha_challenge (ALTCHA) "
                                        "и передайте решение в captcha_token"}})
def login(data: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    email = data.email.lower()
    use_captcha = settings.captcha_enabled
    # Капча проверяется до пароля: без неё подбирать пароль к этому email нельзя
    failures = _fail_count(email) if use_captcha else 0
    if use_captcha and failures >= settings.CAPTCHA_AFTER_FAILURES:
        if not data.captcha_token:
            return _captcha_error(status.HTTP_428_PRECONDITION_REQUIRED, CAPTCHA_REQUIRED, email, failures)
        if not captcha.verify(data.captcha_token, email):
            return _captcha_error(status.HTTP_428_PRECONDITION_REQUIRED, CAPTCHA_FAILED, email, failures)
    user = db.scalars(select(User).where(User.email == email)).first()
    if user is None:
        burn_password_check(data.password)  # одинаковое время ответа для существующих и несуществующих адресов
        if use_captcha:
            return _bad_credentials_with_captcha(email)
        if _fail_count(email) >= MAX_FAILED:
            raise HTTPException(status.HTTP_423_LOCKED, LOCKED_MESSAGE)
        _fail_incr(email)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, BAD_CREDENTIALS)
    # Блокировка остаётся и с капчей — после неверных кодов 2FA (их может вводить только знающий пароль)
    if _is_locked(user):
        burn_password_check(data.password)
        raise HTTPException(status.HTTP_423_LOCKED, LOCKED_MESSAGE)
    if not verify_password(data.password, user.password_hash):
        audit(db, user, "login_failed", f"Неудачная попытка входа: {data.email}", request=request)
        if use_captcha:
            db.commit()
            return _bad_credentials_with_captcha(email)
        _register_failure(user)
        db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, BAD_CREDENTIALS)
    _fail_reset(email)
    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Учётная запись заблокирована администратором")
    if user.totp_enabled:
        return TokenOut(two_factor_required=True, two_factor_token=create_2fa_token(user.id, user.password_hash))
    tokens = _issue_tokens(db, user, request, response)
    audit(db, user, "login", "Вход в систему", request=request)
    db.commit()
    return tokens


@router.post("/2fa", response_model=TokenOut, summary="Второй шаг входа: код из приложения-аутентификатора")
def login_2fa(data: TwoFactorIn, request: Request, response: Response, db: Session = Depends(get_db)):
    try:
        payload = decode_token(data.token, "2fa")
    except jwt.InvalidTokenError:
        raise HTTPException(401, "Сессия входа истекла, войдите заново")
    # Блокировка строки: два параллельных запроса с одним кодом не пройдут оба
    user = db.get(User, int(payload["sub"]), with_for_update=True)
    if (user is None or not user.is_active or not user.totp_enabled or not user.totp_secret
            or not token_matches_password(payload, user.password_hash)):
        raise HTTPException(401, "Сессия входа истекла, войдите заново")
    if _is_locked(user):
        raise HTTPException(status.HTTP_423_LOCKED, LOCKED_MESSAGE)
    counter = totp_match_counter(user.totp_secret, data.code, user.totp_last_counter)
    if counter is None:
        _register_failure(user)
        audit(db, user, "login_failed", "Неверный код 2FA", request=request)
        db.commit()
        raise HTTPException(401, "Неверный код")
    user.totp_last_counter = counter
    tokens = _issue_tokens(db, user, request, response)
    audit(db, user, "login", "Вход в систему (2FA)", request=request)
    db.commit()
    return tokens


@router.post("/refresh", response_model=TokenOut, summary="Обновление access-токена (ротация refresh)")
def refresh(request: Request, response: Response, data: RefreshIn | None = None,
            crm_refresh: str | None = Cookie(default=None, include_in_schema=False),
            db: Session = Depends(get_db)):
    # Токен берётся из HttpOnly-cookie; в теле запроса принимается для перехода со старой версии интерфейса
    token = crm_refresh or (data.refresh_token if data else None)
    try:
        if not token:
            raise jwt.InvalidTokenError("no token")
        payload = decode_token(token, "refresh")
    except jwt.InvalidTokenError:
        _clear_refresh_cookie(response)
        raise HTTPException(401, "Сессия истекла, войдите заново", headers=_cleared_cookie_headers(response))
    row = db.scalars(select(RefreshToken).where(RefreshToken.jti == payload["jti"]).with_for_update()).first()
    if row is None or row.revoked:
        if row is not None:
            # Повторное использование отозванного токена — признак кражи: отзываем все сессии
            _revoke_all_sessions(db, row.user_id)
            db.commit()
        _clear_refresh_cookie(response)
        raise HTTPException(401, "Сессия истекла, войдите заново", headers=_cleared_cookie_headers(response))
    user = db.get(User, row.user_id)
    if user is None or not user.is_active:
        _clear_refresh_cookie(response)
        raise HTTPException(401, "Учётная запись заблокирована", headers=_cleared_cookie_headers(response))
    row.revoked = True
    tokens = _issue_tokens(db, user, request, response)
    db.commit()
    return tokens


def _cleared_cookie_headers(response: Response) -> dict[str, str]:
    """HTTPException не несёт заголовки объекта Response — передаём удаление cookie явно."""
    return {"set-cookie": response.headers["set-cookie"]}


@router.post("/logout", summary="Выход (отзыв refresh-токена)")
def logout(response: Response, data: RefreshIn | None = None,
           crm_refresh: str | None = Cookie(default=None, include_in_schema=False),
           db: Session = Depends(get_db)):
    token = crm_refresh or (data.refresh_token if data else None)
    if token:
        try:
            payload = decode_token(token, "refresh")
            row = db.scalars(select(RefreshToken).where(RefreshToken.jti == payload["jti"])).first()
            if row:
                row.revoked = True
                db.commit()
        except jwt.InvalidTokenError:
            pass
    _clear_refresh_cookie(response)
    return {"detail": "ok"}


def me_out(user: User) -> MeOut:
    out = MeOut.model_validate(user)
    out.permissions = permissions_for(user.role)
    out.telegram_linked = bool(user.telegram_chat_id)
    return out


@router.get("/me", response_model=MeOut, summary="Текущий пользователь и его права")
def me(user: User = Depends(get_current_user)):
    return me_out(user)


@router.patch("/me", response_model=MeOut, summary="Изменение профиля")
def update_me(data: ProfileUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(user, k, v)
    db.commit()
    return me_out(user)


@router.post("/me/password", response_model=PasswordChanged,
             summary="Смена пароля (все остальные сессии завершаются)")
def change_password(data: PasswordChange, request: Request, response: Response,
                    user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not verify_password(data.current_password, user.password_hash):
        raise HTTPException(400, "Текущий пароль указан неверно")
    err = validate_password_strength(data.new_password)
    if err:
        raise HTTPException(422, err)
    user.password_hash = hash_password(data.new_password)
    user.must_change_password = False
    # Все ранее выданные токены (в том числе на других устройствах) перестают действовать: access-токены
    # привязаны к отпечатку пароля, refresh-токены отзываются. Текущая сессия получает новую пару токенов
    drop_all_sessions(db, user.id)
    tokens = _issue_tokens(db, user, request, response)
    audit(db, user, "password_change", "Смена пароля", entity="user", entity_id=user.id, request=request)
    db.commit()
    return PasswordChanged(detail="Пароль изменён", access_token=tokens.access_token)


def _confirm_password(db: Session, user: User, password: str, request: Request) -> None:
    """Повторный ввод пароля для опасных действий: украденной сессии недостаточно, чтобы изменить 2FA.
    Неверный пароль учитывается в блокировке так же, как при входе."""
    if _is_locked(user):
        raise HTTPException(status.HTTP_423_LOCKED, LOCKED_MESSAGE)
    if not verify_password(password, user.password_hash):
        _register_failure(user)
        audit(db, user, "login_failed", "Неверный пароль при изменении 2FA", request=request)
        db.commit()
        raise HTTPException(400, "Неверный пароль")


@router.post("/me/2fa/setup", response_model=TotpSetupOut, summary="Начать подключение 2FA (нужен пароль)")
def totp_setup(data: TotpSetupIn, request: Request, user: User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    _confirm_password(db, user, data.password, request)
    if user.totp_enabled:
        # Иначе укравший токен мог бы «перенастроить» 2FA и тем самым отключить её без кода
        raise HTTPException(400, "Двухфакторная аутентификация уже включена. Чтобы перенастроить её, "
                                 "сначала отключите 2FA кодом из приложения")
    secret = pyotp.random_base32()
    user.totp_secret = secret
    user.totp_last_counter = None
    db.commit()
    url = pyotp.TOTP(secret).provisioning_uri(name=user.email, issuer_name=settings.APP_NAME)
    return TotpSetupOut(secret=secret, otpauth_url=url)


@router.post("/me/2fa/enable", summary="Подтвердить подключение 2FA кодом")
def totp_enable(data: TotpCodeIn, request: Request, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    if user.totp_enabled:
        raise HTTPException(400, "Двухфакторная аутентификация уже включена")
    counter = totp_match_counter(user.totp_secret, data.code, user.totp_last_counter)
    if counter is None:
        raise HTTPException(400, "Неверный код")
    user.totp_last_counter = counter
    user.totp_enabled = True
    audit(db, user, "2fa_enabled", "Включена двухфакторная аутентификация", request=request)
    db.commit()
    return {"detail": "Двухфакторная аутентификация включена"}


@router.post("/me/2fa/disable", summary="Отключить 2FA (нужны пароль и код)")
def totp_disable(data: TotpDisableIn, request: Request, user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    _confirm_password(db, user, data.password, request)
    if user.totp_enabled and totp_match_counter(user.totp_secret, data.code, user.totp_last_counter) is None:
        raise HTTPException(400, "Неверный код")
    user.totp_enabled = False
    user.totp_secret = None
    user.totp_last_counter = None
    audit(db, user, "2fa_disabled", "Отключена двухфакторная аутентификация", request=request)
    db.commit()
    return {"detail": "Двухфакторная аутентификация отключена"}


@router.post("/me/telegram", summary="Получить ссылку для подключения Telegram-бота")
def telegram_link(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not telegram.enabled():
        raise HTTPException(400, "Telegram-бот не настроен администратором (TELEGRAM_BOT_TOKEN)")
    user.telegram_link_code = random_token(8)
    db.commit()
    username = telegram.bot_username()
    return {"code": user.telegram_link_code,
            "url": f"https://t.me/{username}?start={user.telegram_link_code}" if username else None}


@router.delete("/me/telegram", summary="Отключить Telegram")
def telegram_unlink(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    user.telegram_chat_id = None
    user.notify_telegram = False
    db.commit()
    return {"detail": "Telegram отключён"}
