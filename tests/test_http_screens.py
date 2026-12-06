"""주요 화면이 빈 DB에서도 200으로 렌더되는지. 테스트 전용 Postgres(ggeol_test)가 필요하다."""

import pytest
from fastapi.testclient import TestClient

from tests.conftest import login

SCREENS = [
    "/consult",  # 상담 홈
    "/trades",  # 매매 기록
    "/trades/import",  # 가져오기
    "/trades/tagging",  # 이유 태깅
    "/trades/cleanup",  # 정리할 결정
    "/positions",  # 보유 현황
    "/report",  # 껄껄껄 리포트
    "/backtest",  # 성적표·엔진 백테스트
]


@pytest.mark.parametrize("path", SCREENS)
def test_screen_renders_on_empty_db(db_client: TestClient, path: str):
    login(db_client)
    resp = db_client.get(path)
    assert resp.status_code == 200, resp.text[:300]
    assert resp.headers["content-type"].startswith("text/html")


def test_export_csv_on_empty_db(db_client: TestClient):
    login(db_client)
    resp = db_client.get("/trades/export.csv")
    assert resp.status_code == 200
    assert "csv" in resp.headers["content-type"]


def test_root_redirects_to_consult(db_client: TestClient):
    login(db_client)
    resp = db_client.get("/", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/consult"
