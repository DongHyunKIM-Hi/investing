"""HTTP·DB 테스트 공용 픽스처.

원칙
- 운영 DB는 절대 건드리지 않는다. 앱 모듈이 만드는 전역 엔진부터 임시 SQLite 파일을 보게 하고,
  DB가 필요한 테스트는 이름에 test가 든 별도 DB를 만들어 쓰며 테스트마다 트랜잭션을 되돌려 격리한다.
- 기본은 SQLite(운영과 같은 방언, ADR-0003)라 아무것도 설치하지 않아도 전부 돈다.
  Postgres로도 돌리려면 TEST_DATABASE_URL=postgresql+psycopg://.../ggeol_test (CI가 둘 다 돌린다).
  Postgres에 연결할 수 없으면 DB가 필요한 테스트만 건너뛴다.
- DB를 안 쓰는 테스트에서도 실수로 DB에 닿지 않게 get_db를 막아 둔다.
"""

import os
import tempfile
from collections.abc import Iterator

# app 모듈을 import하기 전에 — 전역 엔진이 .env의 운영 DB 대신 임시 파일을 보게 한다
_TMP = tempfile.mkdtemp(prefix="ggeol-test-")
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP}/app.db"
# 데이터 홈도 임시 폴더로 — 리포의 .env(LOG_FILE 등)를 읽지 않아 운영 로그·업로드 폴더에 쓰지 않는다
os.environ["GGEOL_HOME"] = f"{_TMP}/home"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.engine import Engine, make_url  # noqa: E402
from sqlalchemy.exc import OperationalError  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

import app.models  # noqa: E402, F401  — create_all이 전체 테이블을 알도록
from app.config import settings  # noqa: E402
from app.db import Base, get_db, make_engine  # noqa: E402
from app.main import app  # noqa: E402
from app.routers import auth  # noqa: E402
from app.schema import ensure_schema  # noqa: E402

TEST_PASSWORD = "test-pw"
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", f"sqlite:///{_TMP}/ggeol_test.db")


def login(client: TestClient) -> None:
    resp = client.post("/login", data={"password": TEST_PASSWORD}, follow_redirects=False)
    assert resp.status_code == 303


def _patch_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "app_password", TEST_PASSWORD)
    monkeypatch.setattr(auth, "FAIL_DELAY", 0.0)  # 실패 지연 때문에 테스트가 느려지지 않게


@pytest.fixture(scope="session")
def db_engine() -> Iterator[Engine]:
    url = make_url(TEST_DATABASE_URL)
    name = url.database or ""
    if url.get_backend_name() == "sqlite":
        if "test" not in name.rsplit("/", 1)[-1] or not name.startswith(_TMP):
            raise RuntimeError(f"SQLite 테스트 DB는 임시 폴더의 *test* 파일이어야 한다: {name!r}")
        engine = make_engine(TEST_DATABASE_URL)
        ensure_schema(engine)  # 운영과 같은 경로(create_all + alembic 도장)로 만든다
        yield engine
        engine.dispose()
        return
    if "test" not in name:
        raise RuntimeError(f"테스트 DB는 이름에 test가 있어야 한다: {name!r}")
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
