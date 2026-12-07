"""보안 헤더·세션 쿠키 속성·로그인 실패 로그·벤더 자산. DB를 쓰지 않는다."""

import logging

import pytest
from fastapi.testclient import TestClient

from tests.conftest import TEST_PASSWORD


def test_security_headers_on_pages(client: TestClient):
    resp = client.get("/login")
    csp = resp.headers["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "form-action 'self'" in csp
    assert "object-src 'none'" in csp
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["referrer-policy"] == "same-origin"


def test_security_headers_on_redirects_too(client: TestClient):
    resp = client.get("/trades", follow_redirects=False)
    assert "content-security-policy" in resp.headers
    assert resp.headers["x-content-type-options"] == "nosniff"


def test_session_cookie_flags(client: TestClient):
    resp = client.post("/login", data={"password": TEST_PASSWORD}, follow_redirects=False)
    cookie = resp.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "max-age=1209600" in cookie  # 2주


def test_login_failure_logged_with_ip(client: TestClient, caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.WARNING, logger="app.routers.auth"):
        client.post("/login", data={"password": "wrong"})
    assert any("로그인 실패" in m and "testclient" in m for m in caplog.messages)


def test_login_failure_log_uses_forwarded_for_behind_proxy(
    client: TestClient, caplog: pytest.LogCaptureFixture
):
    with caplog.at_level(logging.WARNING, logger="app.routers.auth"):
        client.post(
            "/login",
            data={"password": "wrong"},
            headers={"X-Forwarded-For": "203.0.113.9, 10.0.0.1"},
        )
    assert any("203.0.113.9" in m for m in caplog.messages)


def test_vendored_assets_served_and_no_cdn(client: TestClient):
    assert client.get("/static/vendor/pico.min.css").status_code == 200
    assert client.get("/static/vendor/htmx.min.js").status_code == 200
    html = client.get("/login").text
    assert "cdn.jsdelivr.net" not in html
    assert "unpkg.com" not in html
