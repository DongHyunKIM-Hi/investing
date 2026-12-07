"""읽기 전용 /api/v1 — Bearer 인증과 다섯 엔드포인트. 테스트 전용 Postgres 필요."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Decision

TOKEN = "test-api-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def api_client(db_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(settings, "api_token", TOKEN)
    return db_client


def test_api_requires_bearer_token(api_client: TestClient):
    resp = api_client.get("/api/v1/decisions")
    assert resp.status_code == 401
    assert resp.headers["content-type"].startswith("application/json")  # 로그인 리다이렉트가 아님
    resp = api_client.get("/api/v1/decisions", headers={"Authorization": "Bearer wrong"})
    assert resp.status_code == 401


def test_api_disabled_when_token_unset(db_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "api_token", "")
    resp = db_client.get("/api/v1/decisions", headers={"Authorization": "Bearer "})
    assert resp.status_code == 401  # 빈 토큰 일치로 뚫리면 안 된다


def test_api_unknown_path_is_json_404(api_client: TestClient):
    resp = api_client.get("/api/v1/nothing", headers=AUTH)
    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/json")


def test_endpoints_on_empty_db(api_client: TestClient):
    assert api_client.get("/api/v1/decisions", headers=AUTH).json() == []
    assert api_client.get("/api/v1/positions", headers=AUTH).json() == []
    sc = api_client.get("/api/v1/scorecard", headers=AUTH).json()
    assert set(sc) == {"buy", "sell"}
    rep = api_client.get("/api/v1/report", headers=AUTH).json()
    assert "overall" in rep and "mistakes" in rep


def test_decision_filters_detail_and_404(api_client: TestClient, db_session: Session):
    d = Decision(
        ticker="NVDA",
        side="buy",
        source="consult",
        decided_on=date(2026, 12, 1),
        reason_tags=["dip_buy"],
        similar_ids=[],
        user_action="pending",
    )
    db_session.add(d)
    db_session.flush()

    rows = api_client.get("/api/v1/decisions", headers=AUTH, params={"ticker": "nvda"}).json()
    assert [r["id"] for r in rows] == [d.id]
    assert rows[0]["reason_tags"] == ["dip_buy"]
    assert api_client.get("/api/v1/decisions", headers=AUTH, params={"ticker": "TSLA"}).json() == []

    detail = api_client.get(f"/api/v1/decisions/{d.id}", headers=AUTH).json()
    assert detail["ticker"] == "NVDA"
    assert detail["fills"] == []
    assert api_client.get("/api/v1/decisions/999999", headers=AUTH).status_code == 404
