"""SQLite 운영 DB의 스키마 관리·트랜잭션·시각 저장 (ADR-0003).

- ensure_schema: 빈 DB 생성 → head 도장, ADR-0002 설치본(도장 없음) 이어받기, 새 리비전 적용
- 트랜잭션: savepoint 롤백이 실제로 되돌려지는지 (레거시 sqlite3 모드에선 안 된다)
- UTCDateTime: SQLite가 시간대를 버려도 읽은 값은 UTC aware — 재계산 신선도 계산이 안 터진다
"""

import shutil
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import func, inspect, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import Base, make_engine
from app.models import JobRun
from app.paths import HOME_DIR
from app.schema import MIGRATIONS_DIR, SQLITE_BASELINE, ensure_schema
from app.services.jobs import RECOMPUTE, is_stale, last_run, record_run


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    eng = make_engine(f"sqlite:///{tmp_path}/ggeol.db")
    yield eng
    eng.dispose()


def revision(eng: Engine) -> str | None:
    with eng.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def test_empty_db_is_created_and_stamped(engine: Engine):
    assert ensure_schema(engine) == "created"
    assert revision(engine) == SQLITE_BASELINE  # 지금 head
    assert ensure_schema(engine) == "current"  # 두 번째 기동은 아무것도 안 한다


def test_adr0002_install_without_alembic_is_adopted(engine: Engine):
    Base.metadata.create_all(engine)  # 2026-12-08 SQLite 모드가 만들던 방식 (도장 없음)
    assert ensure_schema(engine) in ("stamped", "upgraded")
    assert revision(engine) == SQLITE_BASELINE


def test_created_schema_matches_models(engine: Engine):
    """다음 `alembic revision --autogenerate`가 엉뚱한 차이를 만들지 않게 (타입 비교 포함)."""
    ensure_schema(engine)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []


def test_new_revision_is_applied_in_batch_mode(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """모델이 바뀐 다음 날의 운영 DB: 기동만으로 새 리비전(컬럼 추가)이 적용된다."""
    ensure_schema(engine)
    migrations = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS_DIR, migrations)
    (migrations / "versions" / "zz_test_add_column.py").write_text(
        f'''
import sqlalchemy as sa
from alembic import op

revision = "zz_test"
down_revision = "{SQLITE_BASELINE}"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("job_runs") as batch:
        batch.add_column(sa.Column("note", sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table("job_runs") as batch:
        batch.drop_column("note")
''',
        encoding="utf-8",
    )
    monkeypatch.setattr("app.schema.MIGRATIONS_DIR", migrations)
    assert ensure_schema(engine) == "upgraded"
    assert revision(engine) == "zz_test"
    cols = {c["name"] for c in inspect(engine).get_columns("job_runs")}
    assert "note" in cols


def test_postgres_is_left_to_alembic_cli():
    eng = make_engine("postgresql+psycopg://u:p@localhost:1/none")  # 연결하지 않는다
    assert ensure_schema(eng) == "skipped"


def test_savepoint_rollback_really_rolls_back(engine: Engine):
    """테스트 격리(conftest)와 마이그레이션 원자성이 기대는 동작. 레거시 sqlite3 모드에선 깨진다."""
    ensure_schema(engine)
    conn = engine.connect()
    outer = conn.begin()
    session = Session(bind=conn, join_transaction_mode="create_savepoint")
    session.add(JobRun(name=RECOMPUTE, ok=True))
    session.commit()  # savepoint 해제 — 바깥 트랜잭션은 아직 열려 있다
    session.close()
    outer.rollback()
    conn.close()
    with Session(engine) as fresh:
        assert fresh.scalar(select(func.count()).select_from(JobRun)) == 0


def test_timestamps_come_back_utc_aware(engine: Engine):
    ensure_schema(engine)
    kst = timezone(timedelta(hours=9))
    at = datetime(2026, 12, 9, 8, 0, tzinfo=kst)
    with Session(engine) as db:
        db.add(JobRun(name="explicit", ran_at=at))
        record_run(db, RECOMPUTE, [])  # 직접 넣은 UTC 시각
        db.add(JobRun(name="server_default"))  # CURRENT_TIMESTAMP (UTC 문자열)
        db.commit()
    with Session(engine) as db:
        explicit = db.scalars(select(JobRun).where(JobRun.name == "explicit")).one()
        assert explicit.ran_at == at and explicit.ran_at.tzinfo is not None
        default = db.scalars(select(JobRun).where(JobRun.name == "server_default")).one()
        assert default.ran_at.tzinfo is not None
        now = datetime.now(UTC)
        assert abs(now - default.ran_at) < timedelta(minutes=5)
        assert is_stale(last_run(db, RECOMPUTE), now) is False  # naive였으면 TypeError


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("sqlite:///data/ggeol.db", f"sqlite:///{HOME_DIR}/data/ggeol.db"),
        ("sqlite:////abs/ggeol.db", "sqlite:////abs/ggeol.db"),
        ("sqlite:///:memory:", "sqlite:///:memory:"),
        ("postgresql+psycopg://u:p@h/db", "postgresql+psycopg://u:p@h/db"),
    ],
)
def test_sqlite_relative_path_is_anchored_to_project(given: str, expected: str):
    """cron·MCP 서버·터미널이 어디서 시작하든 같은 파일을 본다."""
    assert Settings(database_url=given).database_url == expected
