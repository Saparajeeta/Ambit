"""Regression tests for the pre-ship hardening pass (input bounds, headers, health, error leakage, XSS, indexes)."""
import html
import os
import sqlite3
import sys
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from main import app
from audit.logger import sanitize_for_log, init_db

client = TestClient(app)
HDR = {"X-Merchant-Key": "sk_test_merchant_a"}


def test_health_endpoint_ok_and_unauthenticated():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "db": "ok"}


def test_security_headers_present():
    r = client.get("/health")
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["Referrer-Policy"] == "no-referrer"
    assert r.headers["Cache-Control"] == "no-store"
    assert "Strict-Transport-Security" not in r.headers  # opt-in, only valid behind TLS


def test_hsts_is_opt_in(monkeypatch):
    monkeypatch.setenv("AMBIT_ENABLE_HSTS", "true")
    assert "max-age" in client.get("/health").headers["Strict-Transport-Security"]


def test_chat_rejects_oversized_query():
    r = client.post("/chat", headers=HDR, json={"query": "x" * 2001, "merchant_id": "merchant_a"})
    assert r.status_code == 422


def test_chat_rejects_empty_query_and_unknown_actor():
    assert client.post("/chat", headers=HDR, json={"query": "", "merchant_id": "merchant_a"}).status_code == 422
    r = client.post("/chat", headers=HDR, json={"query": "hi", "merchant_id": "merchant_a", "actor_type": "root"})
    assert r.status_code == 422


def test_unhandled_errors_do_not_leak_internals():
    safe_client = TestClient(app, raise_server_exceptions=False)
    with patch("main.get_merchant_config", side_effect=RuntimeError("SELECT * FROM secret_table /etc/passwd")):
        r = safe_client.post("/chat", headers=HDR, json={"query": "hello", "merchant_id": "merchant_a"})
    assert r.status_code == 500
    assert r.json()["message"] == "Internal server error"
    assert "secret_table" not in r.text


def test_sanitize_for_log_redacts_admin_and_mandate_secrets():
    out = sanitize_for_log("boom test_admin and test_mandate_secret and test_webhook")
    assert "test_admin" not in out and "test_mandate_secret" not in out and "test_webhook" not in out


def test_hot_path_indexes_exist():
    init_db()
    conn = sqlite3.connect(os.environ["AMBIT_DB_PATH"])
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    conn.close()
    assert {"idx_logs_merchant_event", "idx_logs_session_event", "idx_webhook_events_order"} <= names


def test_dashboard_escapes_user_content_in_html_bubbles():
    """The dashboard renders chat bubbles with unsafe_allow_html; user text must be escaped first."""
    src = open(os.path.join(os.path.dirname(__file__), "..", "dashboard", "app.py"), encoding="utf-8").read()
    assert "html.escape(str(msg[\"content\"]))" in src
    assert "{msg[\"content\"]}</div>" not in src
    assert html.escape("<img src=x onerror=alert(1)>") == "&lt;img src=x onerror=alert(1)&gt;"
