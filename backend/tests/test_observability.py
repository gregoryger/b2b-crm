"""Наблюдаемость: X-Request-ID, журнал запросов, метрики Prometheus, ответ об ошибке 500."""
import json
import logging

from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.observability import JsonFormatter, RequestIdFilter, request_id_var


def test_request_id_generated_and_echoed(client):
    r = client.get("/api/v1/auth/me")
    rid = r.headers["x-request-id"]
    assert len(rid) == 32

    r = client.get("/api/v1/auth/me", headers={"X-Request-ID": "nginx-abc-123456"})
    assert r.headers["x-request-id"] == "nginx-abc-123456"

    # Произвольный мусор от клиента не попадает в логи как есть
    r = client.get("/api/v1/auth/me", headers={"X-Request-ID": "bad id\nwith newline"})
    assert r.headers["x-request-id"] != "bad id\nwith newline" and len(r.headers["x-request-id"]) == 32


def test_access_log_has_route_status_and_request_id(client, head, caplog):
    company_id = head.get("/companies").json()["items"][0]["id"]
    with caplog.at_level(logging.INFO, logger="crm.access"):
        client.get(f"/api/v1/companies/{company_id}", headers={**head.h, "X-Request-ID": "trace-0000-0001"})
    rec = next(r for r in caplog.records if r.name == "crm.access" and r.path == f"/api/v1/companies/{company_id}")
    assert rec.route == "/api/v1/companies/{company_id}"
    assert rec.status == 200 and rec.duration_ms >= 0
    assert rec.request_id == "trace-0000-0001"


def test_unhandled_error_returns_request_id(client, caplog):
    from app.main import app

    def boom():
        raise RuntimeError("test failure")

    app.add_api_route("/api/v1/__test_boom", boom, methods=["GET"])
    try:
        with TestClient(app, raise_server_exceptions=False) as c, caplog.at_level(logging.ERROR, logger="crm"):
            r = c.get("/api/v1/__test_boom", headers={"X-Request-ID": "boom-req-000001"})
    finally:
        app.router.routes = [rt for rt in app.router.routes if getattr(rt, "path", "") != "/api/v1/__test_boom"]
    assert r.status_code == 500
    assert r.json()["request_id"] == "boom-req-000001"
    assert "boom-req-000001" in r.json()["detail"]
    assert r.headers["x-request-id"] == "boom-req-000001"
    assert "test failure" not in r.text
    err = next(x for x in caplog.records if x.levelno == logging.ERROR and x.name == "crm")
    assert err.request_id == "boom-req-000001"


def test_metrics_disabled_without_token(client, monkeypatch):
    monkeypatch.setattr(settings, "METRICS_TOKEN", "")
    assert client.get("/api/metrics").status_code == 404


def test_metrics_require_token(client, head, monkeypatch):
    monkeypatch.setattr(settings, "METRICS_TOKEN", "metrics-secret-token")
    assert client.get("/api/metrics").status_code == 401
    assert client.get("/api/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401

    head.get("/companies")
    r = client.get("/api/metrics", headers={"Authorization": "Bearer metrics-secret-token"})
    assert r.status_code == 200
    body = r.text
    assert 'crm_http_requests_total{method="GET",route="/api/v1/companies",status="200"}' in body
    assert "crm_http_request_duration_seconds_bucket" in body
    # Служебные запросы не засоряют метрики
    assert 'route="/api/metrics"' not in body and 'route="/api/health"' not in body


def test_unknown_paths_share_one_label(client, monkeypatch):
    monkeypatch.setattr(settings, "METRICS_TOKEN", "metrics-secret-token")
    for i in range(3):
        client.get(f"/api/v1/no-such-thing-{i}")
    body = client.get("/api/metrics", headers={"Authorization": "Bearer metrics-secret-token"}).text
    assert 'route="unmatched"' in body and "no-such-thing" not in body


def test_json_formatter():
    record = logging.LogRecord("crm", logging.WARNING, __file__, 1, "Привет, %s", ("мир",), None)
    record.duration_ms = 12.5
    token = request_id_var.set("rid-json-000001")
    try:
        RequestIdFilter().filter(record)
    finally:
        request_id_var.reset(token)
    data = json.loads(JsonFormatter().format(record))
    assert data["message"] == "Привет, мир"
    assert data["level"] == "WARNING" and data["request_id"] == "rid-json-000001"
    assert data["duration_ms"] == 12.5 and data["ts"].endswith("Z")
