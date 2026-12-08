from collections.abc import Iterator
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings


def make_engine(url: str) -> Engine:
    """DATABASE_URL에 맞는 엔진. Postgres(기본)와 SQLite(로컬 배포판, 설치 0) 둘 다 지원."""
    if url.startswith("sqlite"):
        path = url.removeprefix("sqlite:///")
        if path and path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)  # 첫 실행에 data/ 가 없어도 되게
        # FastAPI는 스레드 풀에서 요청을 처리하므로 커넥션이 스레드를 넘나든다
        eng = create_engine(url, connect_args={"check_same_thread": False})

        @event.listens_for(eng, "connect")
        def _sqlite_pragmas(dbapi: Any, _record: Any) -> None:
            cur = dbapi.cursor()
            cur.execute("PRAGMA foreign_keys=ON")  # ondelete CASCADE/SET NULL이 동작하게
            cur.execute("PRAGMA journal_mode=WAL")  # cron(recompute)과 웹이 동시에 써도 덜 막히게
            cur.close()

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
