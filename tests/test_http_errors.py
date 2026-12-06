"""에러 핸들러 렌더링과 상세 비노출. DB를 쓰지 않는다."""

from fastapi.testclient import TestClient

from app.main import app
from tests.conftest import login

SECRET = "postgresql://ggeol:secret-password@internal-host"


@app.get("/_boom")
def _boom() -> None:  # 테스트 전용: 처리되지 않은 예외 경로
    raise RuntimeError(f"connection failed: {SECRET}")


def test_404_renders_error_page(client: TestClient):
    login(client)
    resp = client.get("/no-such-page")
    assert resp.status_code == 404
    assert "그런 페이지가 없어요" in resp.text


def test_500_renders_error_page_without_details(client: TestClient):
    login(client)
    resp = client.get("/_boom")
    assert resp.status_code == 500
    assert "처리 중 문제가 생겼어요" in resp.text
    assert SECRET not in resp.text  # 예외 상세(호스트·비밀번호)는 로그에만


def test_health_subpath_errors_stay_json(client: TestClient):
    # /health는 모니터링이 읽으므로 HTTPException도 HTML이 아닌 JSON으로
    resp = client.get("/health/no-such")
    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {"detail": "Not Found"}
