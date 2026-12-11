"""Наблюдаемость: идентификатор запроса в логах, JSON-логи, метрики Prometheus, Sentry.

- Каждый запрос получает X-Request-ID (берётся у nginx или создаётся). Он есть в каждой строке лога этого
  запроса, в заголовке ответа и в теле ответа об ошибке 500 — по нему пользователь сообщает о проблеме,
  а администратор находит её в логах.
- LOG_FORMAT=json — логи в JSON (одна строка — одно событие) для Loki / ELK / Yandex Cloud Logging.
- Метрики Prometheus: GET /api/metrics с заголовком «Authorization: Bearer <METRICS_TOKEN>».
  Без METRICS_TOKEN эндпоинт отключён. Наружу через nginx он не публикуется — Prometheus опрашивает
  backend:8000 внутри сети Docker. При нескольких воркерах uvicorn метрики собираются из всех процессов
  (PROMETHEUS_MULTIPROC_DIR, задаётся в Dockerfile).
- SENTRY_DSN — отправка необработанных ошибок в Sentry (по умолчанию выключено).
"""
import contextvars
import hmac
import json
import logging
import os
import re
import time
import uuid

from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram, generate_latest
from prometheus_client import multiprocess
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import settings

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")
_VALID_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")

log = logging.getLogger("crm.access")


# ---------- Логи ----------

class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        return True


class JsonFormatter(logging.Formatter):
    _SKIP = set(logging.LogRecord("", 0, "", 0, "", None, None).__dict__) | {"message", "request_id", "asctime"}

    def format(self, record: logging.LogRecord) -> str:
        data = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": getattr(record, "request_id", "-"),
        }
        # Поля, переданные через extra={...}
        data.update({k: v for k, v in record.__dict__.items() if k not in self._SKIP and not k.startswith("_")})
        if record.exc_info:
            data["exception"] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False, default=str)


def setup_logging() -> None:
    handler = logging.StreamHandler()
    handler.addFilter(RequestIdFilter())
    if settings.LOG_FORMAT == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s [%(request_id)s]: %(message)s"))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(settings.LOG_LEVEL.upper())


# ---------- Метрики ----------

REQUESTS = Counter("crm_http_requests_total", "HTTP-запросы к API", ["method", "route", "status"])
LATENCY = Histogram("crm_http_request_duration_seconds", "Время обработки запроса к API", ["method", "route"],
                    buckets=(0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10))


def _route_template(scope: Scope) -> str:
    """Шаблон маршрута (/api/v1/companies/{company_id}), а не фактический путь — иначе у метрик
    были бы миллионы значений метки."""
    route = scope.get("route")
    return getattr(route, "path", None) or "unmatched"


def metrics_response(request: Request) -> Response:
    token = settings.METRICS_TOKEN
    if not token:
        return Response(status_code=404)
    auth = request.headers.get("authorization", "")
    if not hmac.compare_digest(auth.encode(), f"Bearer {token}".encode()):
        return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
        data = generate_latest(registry)
    else:
        from prometheus_client import REGISTRY

        data = generate_latest(REGISTRY)
    return Response(data, media_type=CONTENT_TYPE_LATEST)


# ---------- Промежуточный слой ----------

class ObservabilityMiddleware:
    """X-Request-ID, строка журнала доступа и метрики для каждого запроса к API.

    Написан как «чистый» ASGI-middleware: в отличие от BaseHTTPMiddleware он не мешает передаче
    contextvars в обработчики и не буферизует потоковые ответы.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        incoming = headers.get(b"x-request-id", b"").decode("latin-1")
        rid = incoming if _VALID_ID.match(incoming) else uuid.uuid4().hex
        # Обработчик необработанных ошибок вызывается снаружи этого слоя (ServerErrorMiddleware), когда
        # contextvar уже сброшен, — поэтому идентификатор дублируется в scope
        scope.setdefault("state", {})["request_id"] = rid
        token = request_id_var.set(rid)
        started = time.perf_counter()
        status = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message.setdefault("headers", [])
                message["headers"] = [*message["headers"], (b"x-request-id", rid.encode())]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            elapsed = time.perf_counter() - started
            path = scope.get("path", "")
            if path.startswith("/api/") and path not in ("/api/health", "/api/metrics"):
                route = _route_template(scope)
                method = scope.get("method", "")
                REQUESTS.labels(method, route, str(status)).inc()
                LATENCY.labels(method, route).observe(elapsed)
                log.info("%s %s %s %.0fms", method, path, status, elapsed * 1000,
                         extra={"method": method, "path": path, "route": route, "status": status,
                                "duration_ms": round(elapsed * 1000, 1)})
            request_id_var.reset(token)


def current_request_id(request: Request) -> str:
    return getattr(request.state, "request_id", None) or request_id_var.get()


# ---------- Фоновые задачи ----------

def setup_worker_logging() -> None:
    """Celery: те же формат логов, что и у API; вместо X-Request-ID — идентификатор задачи."""
    from celery.signals import setup_logging as celery_setup_logging, task_postrun, task_prerun

    celery_setup_logging.connect(lambda **_: setup_logging(), weak=False)
    task_prerun.connect(lambda task_id=None, **_: request_id_var.set(task_id or "-"), weak=False)
    task_postrun.connect(lambda **_: request_id_var.set("-"), weak=False)


# ---------- Sentry ----------

def setup_sentry(component: str) -> None:
    if not settings.SENTRY_DSN:
        return
    import sentry_sdk

    sentry_sdk.init(
        dsn=settings.SENTRY_DSN,
        environment=settings.ENV,
        traces_sample_rate=settings.SENTRY_TRACES_SAMPLE_RATE,
        # Без email, IP, cookie, тел запросов и значений локальных переменных: в CRM персональные данные клиентов
        send_default_pii=False,
        include_local_variables=False,
        max_request_body_size="never",
        server_name=component,
    )
