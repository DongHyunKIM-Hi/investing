"""SQLite 스키마 관리 — 빈 DB는 모델로 만들고, 그 뒤엔 alembic 마이그레이션으로 올린다 (ADR-0003).

앱·MCP 서버·스크립트가 시작할 때 `ensure_schema()`를 부른다 — 사용자는 마이그레이션 명령을
몰라도 된다.
Postgres는 지금처럼 `uv run alembic upgrade head`가 관리하므로 여기서 건드리지 않는다.

SQLite에 과거 마이그레이션을 처음부터 돌리지 않는 이유: 초기 리비전들은 Postgres 전용 타입(JSONB)과
NUMERIC 금액으로 쓰여 있어, SQLite에서는 만들어지지 않거나 금액 컬럼이 REAL 친화성을 얻어
Decimal이 float로 변질된다. 그래서 빈 DB는 모델(create_all)로 만들고 head로 도장만 찍는다.
이후 리비전은 양쪽에서 돌아야 한다 (env.py가 SQLite에 batch 모드를 켠다).

  uv run python -m app.schema   # 지금 DATABASE_URL에 직접 실행 (Postgres면 alembic upgrade head)
"""

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, inspect
from sqlalchemy.engine import Engine

import app.models  # noqa: F401  — create_all이 전체 테이블을 알도록
from app.db import Base
from app.db import engine as default_engine
from app.paths import PKG_DIR

# ADR-0002(2026-12-08) SQLite 설치본은 create_all로 만들어졌고 alembic 기록이 없다.
# 그때 모델이 이 리비전과 같았으므로 여기로 도장을 찍은 뒤 이후 리비전을 적용한다.
SQLITE_BASELINE = "1d2b297007b0"


MIGRATIONS_DIR = PKG_DIR / "migrations"  # 패키지 안 — 설치본에도 같이 들어간다


def alembic_config(conn: Connection | None = None) -> Config:
    # alembic.ini를 읽지 않는다 — 읽으면 env.py의 fileConfig가 앱 로깅 설정을 덮어쓰고,
    # 설치본엔 ini가 없다
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    if conn is not None:
        cfg.attributes["connection"] = conn
    return cfg


def ensure_schema(eng: Engine | None = None) -> str:
    """SQLite 스키마를 최신으로. 반환: created|stamped|upgraded|current|skipped(Postgres)."""
    eng = eng if eng is not None else default_engine
    if eng.dialect.name != "sqlite":
        return "skipped"
    # 웹·MCP 서버가 동시에 처음 뜰 때 둘 다 '빈 DB'로 보고 만들지 않게 쓰기 잠금부터 잡는다
    with eng.connect().execution_options(sqlite_begin="IMMEDIATE") as conn:
        # batch 모드의 테이블 재생성(새 테이블 → 복사 → 옛 테이블 DROP)은 외래 키가 켜져 있으면
        # DROP이 ON DELETE를 돌려 자식 행(상담 대화·체결 연결·FIFO 매칭)을 지운다. 이 PRAGMA는
        # 트랜잭션 안에서 무시되므로 BEGIN 전에 드라이버 커넥션에서 직접 끄고,
        # 끝나면 반드시 다시 켠다.
        raw = conn.connection.driver_connection
        assert raw is not None
        raw.execute("PRAGMA foreign_keys=OFF")
        try:
            with conn.begin():
                did = _migrate(conn)
                broken = conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
                if broken:  # 예외 → 롤백: 마이그레이션 전 상태 그대로
                    raise RuntimeError(f"마이그레이션 뒤 외래 키가 어긋남 (롤백함): {broken[:5]}")
            return did
        finally:
            raw.execute("PRAGMA foreign_keys=ON")


def _migrate(conn: Connection) -> str:
    cfg = alembic_config(conn)
    if not set(inspect(conn).get_table_names()) - {"alembic_version"}:
        Base.metadata.create_all(conn)
        command.stamp(cfg, "head")
        return "created"
    did = "current"
    if MigrationContext.configure(conn).get_current_revision() is None:
        command.stamp(cfg, SQLITE_BASELINE)
        did = "stamped"
    head = ScriptDirectory.from_config(cfg).get_current_head()
    if MigrationContext.configure(conn).get_current_revision() != head:
        command.upgrade(cfg, "head")
        did = "upgraded"
    return did


def main() -> None:
    """DB 준비 한 줄 (컨테이너 시작·복원 뒤). SQLite는 ensure_schema, Postgres는 alembic."""
    did = ensure_schema()
    if did == "skipped":
        command.upgrade(alembic_config(), "head")
        did = "alembic upgrade head"
    print(f"스키마: {did}")


if __name__ == "__main__":
    main()
