"""Ограничение частоты запросов (rate limiting) — скользящее окно в Redis.

Счёт ведётся по минутным интервалам, а оценка за последние 60 секунд — как сумма текущего интервала
и доли предыдущего. В отличие от фиксированного окна, на стыке минут нельзя сделать вдвое больше запросов.

По умолчанию 100 запросов в минуту на пользователя (или IP для анонимных запросов),
для входа в систему и публичного приёма лидов — строже, для защиты от перебора и спама.
"""
import logging
import time

import jwt
import redis
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.core.config import settings

log = logging.getLogger(__name__)

_client: redis.Redis | None = None
# Запасной счётчик в памяти процесса: ключ -> (номер интервала, запросов в нём, запросов в предыдущем)
_memory: dict[str, tuple[int, int, int]] = {}
_fallback_warned = False


def _redis() -> redis.Redis | None:
    global _client
    if _client is None:
        try:
            _client = redis.Redis.from_url(settings.REDIS_URL, socket_timeout=0.3, socket_connect_timeout=0.3)
        except Exception:
            return None
    return _client


def _memory_hit(key: str, bucket: int) -> tuple[int, int]:
    """Счёт в памяти, если Redis недоступен (деградация, но без отказа в обслуживании)."""
    global _fallback_warned
    if not _fallback_warned:
        log.warning("Redis недоступен — лимиты запросов считаются в памяти каждого процесса")
        _fallback_warned = True
    if len(_memory) > 10_000:
        for k in [k for k, (b, _, _) in _memory.items() if b < bucket - 1]:
            del _memory[k]
    prev_bucket, cur, prev = _memory.get(key, (bucket, 0, 0))
    if prev_bucket == bucket:
        cur += 1
    elif prev_bucket == bucket - 1:
        cur, prev = 1, cur
    else:
        cur, prev = 1, 0
    _memory[key] = (bucket, cur, prev)
    return cur, prev


def hit(key: str, limit: int, window: int = 60) -> tuple[bool, int]:
    """Учитывает запрос и возвращает (разрешено, осталось)."""
    now = time.time()
    bucket = int(now // window)
    elapsed = (now % window) / window
    current_key, previous_key = f"rl:{key}:{bucket}", f"rl:{key}:{bucket - 1}"
    try:
        r = _redis()
        if r is None:
            raise redis.RedisError("no redis")
        pipe = r.pipeline()
        pipe.incr(current_key)
        pipe.expire(current_key, window * 2 + 5)
        pipe.get(previous_key)
        current, _, previous = pipe.execute()
        previous = int(previous or 0)
        effective_limit = limit
    except redis.RedisError:
        current, previous = _memory_hit(key, bucket)
        # Без общего счётчика запросы одного пользователя расходятся по воркерам uvicorn:
        # делим лимит на число воркеров, чтобы суммарно он оставался прежним
        effective_limit = max(1, -(-limit // max(settings.WEB_WORKERS, 1)))
    estimated = current + previous * (1 - elapsed)
    return estimated <= effective_limit, max(int(effective_limit - estimated), 0)


_counters: dict[str, tuple[int, float]] = {}


def counter_incr(key: str, ttl: int) -> int:
    """Счётчик с временем жизни (TTL отсчитывается от первого события)."""
    try:
        r = _redis()
        if r is None:
            raise redis.RedisError("no redis")
        pipe = r.pipeline()
        pipe.incr(key)
        pipe.expire(key, ttl, nx=True)
        return int(pipe.execute()[0])
    except redis.RedisError:
        now = time.time()
        if len(_counters) > 10_000:  # без Redis: не даём словарю расти бесконечно
            for k in [k for k, (_, exp) in _counters.items() if exp <= now]:
                del _counters[k]
        count, expires = _counters.get(key, (0, now + ttl))
        if expires <= now:
            count, expires = 0, now + ttl
        _counters[key] = (count + 1, expires)
        return count + 1


def counter_get(key: str) -> int:
    try:
        r = _redis()
        if r is None:
            raise redis.RedisError("no redis")
        return int(r.get(key) or 0)
    except redis.RedisError:
        count, expires = _counters.get(key, (0, 0.0))
        return count if expires > time.time() else 0


def counter_reset(key: str) -> None:
    _counters.pop(key, None)
    try:
        r = _redis()
        if r is not None:
            r.delete(key)
    except redis.RedisError:
        pass


def client_ip(request: Request) -> str:
    """IP клиента: заголовок X-Real-IP выставляет nginx (клиентские значения он перезаписывает).
    Порт API наружу не публикуется, поэтому подделать заголовок в обход nginx нельзя."""
    real = request.headers.get("x-real-ip")
    if real:
        return real.strip()
    return request.client.host if request.client else "unknown"


_ip = client_ip


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if not path.startswith("/api/") or request.method == "OPTIONS" or path in ("/api/health",):
            return await call_next(request)
        if path.endswith("/auth/login") or path.endswith("/auth/2fa"):
            key, limit = f"login:{_ip(request)}", settings.LOGIN_RATE_LIMIT_PER_MINUTE
        elif "/public/" in path:
            key, limit = f"public:{_ip(request)}", 30
        else:
            key, limit = f"ip:{_ip(request)}", settings.RATE_LIMIT_PER_MINUTE
            auth = request.headers.get("authorization", "")
            if auth.lower().startswith("bearer "):
                try:
                    payload = jwt.decode(auth[7:], settings.SECRET_KEY, algorithms=["HS256"])
                    key = f"user:{payload['sub']}"
                except jwt.PyJWTError:
                    pass
        allowed, remaining = hit(key, limit)
        if not allowed:
            return JSONResponse({"detail": "Слишком много запросов. Подождите минуту и повторите."}, status_code=429,
                                headers={"Retry-After": "60", "X-RateLimit-Limit": str(limit)})
        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(limit)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
        return response
