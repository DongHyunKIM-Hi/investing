"""PWA 설치 가능성 — 매니페스트·아이콘·head 링크. DB를 쓰지 않는다."""

import json

from fastapi.testclient import TestClient


def test_manifest_is_valid_and_complete(client: TestClient):
    resp = client.get("/static/manifest.json")
    assert resp.status_code == 200
    m = json.loads(resp.text)
    assert m["name"] == "껄무새 탈출"
    assert m["display"] == "standalone"
    assert m["start_url"] == "/"
    sizes = {i["sizes"] for i in m["icons"]}
    assert {"192x192", "512x512"} <= sizes
    assert any(i.get("purpose") == "maskable" for i in m["icons"])
    # 매니페스트가 가리키는 아이콘이 실제로 서빙된다
    for icon in m["icons"]:
        assert client.get(icon["src"]).status_code == 200


def test_pages_link_manifest_and_icons(client: TestClient):
    html = client.get("/login").text
    assert '<link rel="manifest" href="/static/manifest.json">' in html
    assert "apple-touch-icon" in html
    assert '<meta name="theme-color"' in html
    assert client.get("/static/icons/icon-180.png").status_code == 200
