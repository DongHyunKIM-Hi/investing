from collections.abc import Iterator
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings


def make_engine(url: str) -> Engine:
    """DATABASE_URL에 맞는 엔진. SQLite(기본, 설치 0)와 Postgres(선택) 둘 다 지원."""
    if url.startswith("sqlite"):
        path = url.removeprefix("sqlite:///")
        if path and path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)  # 첫 실행에 data/ 가 없어도 되게
        # check_same_thread: FastAPI는 스레드 풀에서 요청을 처리하므로 커넥션이 스레드를 넘나든다
        # timeout: 다른 쪽(cron 재계산·MCP 서버)이 쓰는 중이면 바로 실패하지 않고 30초까지 기다린다
        eng = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})

        @event.listens_for(eng, "connect")
        def _sqlite_connect(dbapi: Any, _record: Any) -> None:
            cur = dbapi.cursor()
            cur.execute("PRAGMA foreign_keys=ON")  # ondelete CASCADE/SET NULL이 동작하게
            cur.execute("PRAGMA journal_mode=WAL")  # cron(recompute)과 웹이 동시에 써도 덜 막히게
            cur.close()
            # sqlite3 드라이버의 레거시 트랜잭션 제어를 끄고 BEGIN은 아래에서 직접 낸다.
            # 레거시 모드는 SELECT·DDL·SAVEPOINT 앞에 BEGIN을 안 내서, 마이그레이션 DDL이
            # 문장마다 확정되고 savepoint 롤백이 안 먹는다 (SQLAlchemy 문서의 권장 레시피)
            dbapi.isolation_level = None

        @event.listens_for(eng, "begin")
        def _sqlite_begin(conn: Connection) -> None:
            # 처음부터 쓰기 잠금이 필요한 곳(스키마 준비)은
            # execution_options(sqlite_begin="IMMEDIATE")
            mode = conn.get_execution_options().get("sqlite_begin", "")
            conn.exec_driver_sql(f"BEGIN {mode}".strip())

        return eng
    # pre_ping: DB가 재시작돼도 죽은 커넥션을 체크아웃 전에 걸러 첫 요청이 500으로 새지 않게
    return create_engine(url, pool_pre_ping=True)


engine = make_engine(settings.database_url)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db() -> Iterator[Session]:
    with SessionLocal() as session:
        yield session
