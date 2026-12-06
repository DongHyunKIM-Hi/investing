"""HTTP 테스트 공용 픽스처.

원칙
- 운영 DB(settings.database_url)는 절대 건드리지 않는다. DB가 필요한 테스트는
  이름에 test가 든 별도 DB(기본 ggeol_test)를 만들어 쓰고, 테스트마다 트랜잭션을
  되돌려 격리한다. Postgres가 없으면 해당 테스트만 건너뛴다.
- DB를 안 쓰는 테스트에서도 실수로 운영 DB에 닿지 않게 get_db를 막아 둔다.
"""

import os
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

import app.models  # noqa: F401  — create_all이 전체 테이블을 알도록
from app.config import settings
from app.db import Base, get_db
from app.main import app
from app.routers import auth

TEST_PASSWORD = "test-pw"
# 기본값은 운영과 같은 서버의 ggeol_test — .env가 포트를 옮겨도(예: 5433 override) 같이 따라간다
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    make_url(settings.database_url)
    .set(database="ggeol_test")
    .render_as_string(hide_password=False),
)


def login(client: TestClient) -> None:
    resp = client.post("/login", data={"password": TEST_PASSWORD}, follow_redirects=False)
    assert resp.status_code == 303


def _patch_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "app_password", TEST_PASSWORD)
    monkeypatch.setattr(auth, "FAIL_DELAY", 0.0)  # 실패 지연 때문에 테스트가 느려지지 않게


@pytest.fixture(scope="session")
def db_engine() -> Iterator[Engine]:
    url = make_url(TEST_DATABASE_URL)
    live = make_url(settings.database_url)
    name = url.database or ""
    if "test" not in name or (url.host, url.port, name) == (live.host, live.port, live.database):
        raise RuntimeError(f"테스트 DB는 이름에 test가 있고 운영 DB와 달라야 한다: {name!r}")
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.execute(
                text("select 1 from pg_database where datname = :name"), {"name": name}
            ).scalar()
            if not exists:
                conn.execute(text(f'create database "{name}"'))
    except OperationalError:
        pytest.skip("Postgres에 연결할 수 없어 DB가 필요한 테스트를 건너뜀")
    finally:
        admin.dispose()
    engine = create_engine(TEST_DATABASE_URL)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def db_session(db_engine: Engine) -> Iterator[Session]:
    """테스트마다 바깥 트랜잭션을 열고 끝나면 되돌린다. 라우터의 commit은 savepoint가 받는다."""
    conn = db_engine.connect()
    trans = conn.begin()
    session = Session(bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False)
    try:
        yield session
    finally:
        session.close()
        trans.rollback()
        conn.close()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """DB 없이 도는 클라이언트. 라우터가 DB에 닿으면 바로 실패해 운영 DB를 지킨다."""
    _patch_auth(monkeypatch)

    def _forbidden() -> Session:
        raise AssertionError("이 테스트는 DB를 쓰지 않는다 — db_client 픽스처를 쓸 것")

    app.dependency_overrides[get_db] = _forbidden
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def db_client(monkeypatch: pytest.MonkeyPatch, db_session: Session) -> Iterator[TestClient]:
    """테스트 DB 세션을 주입한 클라이언트."""
    _patch_auth(monkeypatch)
    app.dependency_overrides[get_db] = lambda: db_session
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c
    finally:
        app.dependency_overrides.pop(get_db, None)
