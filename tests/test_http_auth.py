"""로그인 미들웨어·세션 동작. DB를 쓰지 않는다."""

from fastapi.testclient import TestClient

from tests.conftest import TEST_PASSWORD, login


def test_requires_login(client: TestClient):
    resp = client.get("/trades", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"


def test_redirect_never_reflects_request_path(client: TestClient):
    # 이상한 경로를 줘도 리다이렉트 목적지는 고정 — 오픈 리다이렉트 없음
    for path in ("http://testserver//evil.com/steal", "/%2F%2Fevil.com", "/trades/../admin"):
        resp = client.get(path, follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/login"


def test_login_page_is_public(client: TestClient):
    resp = client.get("/login")
    assert resp.status_code == 200
    assert "로그인" in resp.text


def test_static_is_public(client: TestClient):
    resp = client.get("/static/app.css")
    assert resp.status_code == 200


def test_login_success_creates_session(client: TestClient):
    resp = client.post("/login", data={"password": TEST_PASSWORD}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"
    # 세션이 생겼으니 보호 경로가 더는 로그인으로 보내지 않는다 ("/"는 상담 홈으로 303)
    resp = client.get("/", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/consult"


def test_login_failure_returns_401_without_session(client: TestClient):
    resp = client.post("/login", data={"password": "wrong"}, follow_redirects=False)
    assert resp.status_code == 401
    assert "비밀번호가 틀렸습니다" in resp.text
    resp = client.get("/trades", follow_redirects=False)
    assert resp.status_code == 303  # 여전히 비로그인


def test_logout_clears_session(client: TestClient):
    login(client)
    resp = client.post("/logout", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"
    resp = client.get("/positions", follow_redirects=False)
    assert resp.status_code == 303
