"""SQLite 운영 DB의 스키마 관리·트랜잭션·시각 저장 (ADR-0003).

- ensure_schema: 빈 DB 생성 → head 도장, ADR-0002 설치본(도장 없음) 이어받기, 새 리비전 적용
- 트랜잭션: savepoint 롤백이 실제로 되돌려지는지 (레거시 sqlite3 모드에선 안 된다)
- UTCDateTime: SQLite가 시간대를 버려도 읽은 값은 UTC aware — 재계산 신선도 계산이 안 터진다
"""

import shutil
import sqlite3
import threading
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import func, inspect, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import Base, make_engine
from app.models import ConsultMessage, Decision, Fill, JobRun, LotMatch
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


def _add_revision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, upgrade_body: str) -> None:
    """복사한 마이그레이션 폴더에 리비전 zz_test를 얹고 ensure_schema가 그 폴더를 보게 한다."""
    migrations = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS_DIR, migrations)
    (migrations / "versions" / "zz_test.py").write_text(
        f'''
import sqlalchemy as sa
from alembic import op

revision = "zz_test"
down_revision = "{SQLITE_BASELINE}"
branch_labels = None
depends_on = None


def upgrade():
{upgrade_body}


def downgrade():
    pass
''',
        encoding="utf-8",
    )
    monkeypatch.setattr("app.schema.MIGRATIONS_DIR", migrations)


def test_new_revision_is_applied_on_startup(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """모델이 바뀐 다음 날의 운영 DB: 기동만으로 새 리비전(컬럼 추가)이 적용된다."""
    ensure_schema(engine)
    _add_revision(
        tmp_path,
        monkeypatch,
        """    with op.batch_alter_table("job_runs") as batch:
        batch.add_column(sa.Column("note", sa.Text(), nullable=True))""",
    )
    assert ensure_schema(engine) == "upgraded"
    assert revision(engine) == "zz_test"
    cols = {c["name"] for c in inspect(engine).get_columns("job_runs")}
    assert "note" in cols


def test_table_rebuild_keeps_child_rows(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """SQLite batch 모드는 컬럼 변경을 '새 테이블 → 복사 → 옛 테이블 DROP'으로 한다.

    외래 키가 켜진 채 DROP하면 ON DELETE가 돌아 자식 행(상담 대화 CASCADE, 체결 SET NULL,
    FIFO 매칭 CASCADE)이 조용히 사라진다. 트랜잭션 안에서는 PRAGMA foreign_keys를 못 바꾸므로
    ensure_schema가 BEGIN 전에 끄고, 커밋 전 foreign_key_check로 확인한다.
    """
    ensure_schema(engine)
    with Session(engine) as db:
        d = Decision(ticker="SOXL", side="buy", source="consult", decided_on=date(2026, 12, 8))
        db.add(d)
        db.flush()
        db.add(ConsultMessage(decision_id=d.id, role="user", content=[{"type": "text"}]))
        buy = Fill(
            decision_id=d.id,
            ticker="SOXL",
            side="buy",
            trade_date=date(2026, 12, 8),
            price=Decimal("33.36"),
            quantity=Decimal(30),
            dedup_key="t:buy",
        )
        sell = Fill(
            decision_id=d.id,
            ticker="SOXL",
            side="sell",
            trade_date=date(2026, 12, 9),
            price=Decimal("32.65"),
            quantity=Decimal(30),
            dedup_key="t:sell",
        )
        db.add_all([buy, sell])
        db.flush()
        db.add(
            LotMatch(ticker="SOXL", buy_fill_id=buy.id, sell_fill_id=sell.id, quantity=Decimal(30))
        )
        db.commit()
    _add_revision(
        tmp_path,
        monkeypatch,
        """    with op.batch_alter_table("decisions", recreate="always") as batch:
        batch.alter_column("emotion", type_=sa.String(32), existing_type=sa.String(16))
    with op.batch_alter_table("fills", recreate="always") as batch:
        batch.alter_column("ticker", type_=sa.String(20), existing_type=sa.String(16))""",
    )
    assert ensure_schema(engine) == "upgraded"
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(ConsultMessage)) == 1
        assert db.scalar(select(func.count()).select_from(LotMatch)) == 1
        assert set(db.scalars(select(Fill.decision_id))) == {1}
    with engine.connect() as conn:  # 다음 커넥션에서 외래 키가 다시 켜져 있다
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1


def test_migration_leaving_dangling_references_is_rolled_back(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """외래 키를 끈 채 돌므로, 끝에 foreign_key_check가 어긋남을 잡아 통째로 되돌린다."""
    ensure_schema(engine)
    _add_revision(
        tmp_path,
        monkeypatch,
        '    op.execute("insert into consult_messages (decision_id, role, content) '
        "values (999, 'u', '[]')\")",
    )
    with pytest.raises(RuntimeError, match="외래 키"):
        ensure_schema(engine)
    assert revision(engine) == SQLITE_BASELINE
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(ConsultMessage)) == 0


def test_first_connection_waits_for_a_writer_instead_of_failing(tmp_path: Path):
    """새 파일을 WAL로 바꾸는 순간 다른 쪽이 쓰기 잠금을 잡고 있어도 기다렸다 연결한다.

    WAL 전환은 busy timeout을 따르지 않아, 예전엔 웹·MCP 서버가 동시에 처음 뜨면 하나가 즉시
    'database is locked'로 죽었다 (3프로세스 경합 24회 중 15회). 그 순간을 결정적으로 재현한다.
    """
    path = tmp_path / "fresh.db"
    writer = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    writer.execute("create table t (x)")  # 아직 WAL 아님 (기본 rollback journal)
    writer.execute("BEGIN IMMEDIATE")
    threading.Timer(0.3, lambda: writer.execute("COMMIT")).start()
    eng = make_engine(f"sqlite:///{path}")
    try:
        with eng.connect() as conn:  # 예전 코드: 여기서 즉시 OperationalError
            assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
    finally:
        eng.dispose()
        writer.close()


def test_data_home_with_url_special_characters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """폴더 이름에 %·?가 있어도(예: 'a%20b?c') 설정·엔진·백업이 모두 같은 실제 파일을 가리킨다."""
    from app.backup import sqlite_path

    home = tmp_path / "a%20b?c"
    monkeypatch.setattr("app.config.HOME_DIR", home)
    url = Settings(database_url="sqlite:///data/ggeol.db").database_url
    eng = make_engine(url)
    try:
        assert ensure_schema(eng) == "created"
    finally:
        eng.dispose()
    assert (home / "data" / "ggeol.db").is_file()
    assert sqlite_path(url) == home / "data" / "ggeol.db"
    assert not (tmp_path / "a b").exists() and not (tmp_path / "a%20b").exists()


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
