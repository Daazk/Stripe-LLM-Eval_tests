"""Защитный слой приложения: заголовки, проверка Origin (CSRF), кэширование."""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_security_headers_on_pages_and_api():
    r = client.get("/healthz")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in r.headers["content-security-policy"] and "script-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["referrer-policy"] == "same-origin"


def test_api_is_not_cached_pages_must_revalidate():
    assert client.get("/api/categories").headers["cache-control"] == "no-store"
    assert client.get("/").headers["cache-control"] == "no-cache"
    assert client.get("/static/js/common.js").headers["cache-control"] == "no-cache"


def test_foreign_origin_is_rejected_for_unsafe_methods():
    r = client.post("/api/auth/logout", headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    assert client.post("/api/auth/logout", headers={"Origin": "http://testserver"}).status_code == 204
    assert client.post("/api/auth/logout").status_code == 204  # без Origin (curl, тесты): cookie чужого браузера не используется


def test_foreign_origin_does_not_block_safe_methods():
    assert client.get("/api/categories", headers={"Origin": "http://evil.example"}).status_code == 200


def test_webhook_is_exempt_from_origin_check():
    r = client.post("/api/stripe/webhook", content=b"{}", headers={"Origin": "http://stripe.example"})
    assert r.status_code != 403  # дальше его защищает подпись (400 или 500), а не Origin


def test_pages_are_served():
    for path in ("/", "/success", "/cancel", "/admin"):
        assert client.get(path).status_code == 200
    assert client.get("/static/js/wholesale.js").status_code == 200


def test_healthz_reports_redis_off_in_tests():
    assert client.get("/healthz").json() == {"status": "ok", "redis": "off"}
