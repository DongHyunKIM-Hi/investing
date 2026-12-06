"""/health 응답 — SessionLocal을 가짜로 바꿔 DB 없이 두 경로를 검증한다."""

import pytest
from fastapi.testclient import TestClient

import app.main as main

SECRET = "postgresql://ggeol:secret-password@internal-host"


class _OkSession:
    def __enter__(self):
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def execute(self, *args: object, **kwargs: object) -> None:
        return None


class _DeadSession:
    def __enter__(self):
        raise RuntimeError(f"connection refused: {SECRET}")

    def __exit__(self, *exc: object) -> bool:
        return False


def test_health_ok_before_first_recompute(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(main, "SessionLocal", _OkSession)
    monkeypatch.setattr(main, "last_run", lambda db, name: None)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {
        "ok": True,
        "last_recompute": None,
        "recompute_ok": None,
        "recompute_stale": True,  # 한 번도 안 돌았으면 신선하지 않음
    }


def test_health_db_down_returns_503_without_details(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(main, "SessionLocal", _DeadSession)
    resp = client.get("/health")
    assert resp.status_code == 503
    assert resp.json() == {"ok": False, "db": "unavailable"}
    assert SECRET not in resp.text  # 연결 문자열(호스트·비밀번호)은 로그에만
