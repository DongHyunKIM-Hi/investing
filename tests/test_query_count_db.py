"""쿼리 수 회귀 — 행이 늘어도 SELECT 수가 늘지 않는다 (N+1 방지). 테스트 전용 Postgres 필요."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.models import Decision, Fill
from app.services.consult import holding_of
from tests.conftest import login


@contextmanager
def count_selects(engine: Engine) -> Iterator[list[str]]:
    seen: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *rest: Any) -> None:
        if statement.lstrip().upper().startswith("SELECT"):
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


def seed(db: Session, n: int, start: int = 0) -> None:
    for i in range(start, start + n):
        d = Decision(
            ticker="ZZZT",
            side="buy",
            source="consult",
            decided_on=date(2026, 1, 5) + timedelta(days=i % 180),
            reason_tags=["dip_buy"],
            similar_ids=[],
            user_action="executed",
            outcome={"status": "closed"},
            verdict="recommend",
            target_price=Decimal("120"),
        )
        f = Fill(
            decision=d,
            ticker="ZZZT",
            side="buy",
            trade_date=d.decided_on,
            price=Decimal("100"),
            quantity=Decimal(1),
            dedup_key=f"q{i}",
        )
        db.add_all([d, f])
    db.flush()


def _trades_selects(client: TestClient, engine: Engine) -> int:
    with count_selects(engine) as seen:
        assert client.get("/trades").status_code == 200
    return len(seen)


def test_trades_list_select_count_is_constant(
    db_client: TestClient, db_session: Session, db_engine: Engine
):
    login(db_client)
    seed(db_session, 5)
    small = _trades_selects(db_client, db_engine)
    seed(db_session, 45, start=5)
    large = _trades_selects(db_client, db_engine)
    assert small == large  # 행 수와 무관
    assert large <= 10


def test_holding_of_select_count_is_constant(db_session: Session, db_engine: Engine):
    seed(db_session, 6)
    with count_selects(db_engine) as a:
        holding_of(db_session, "ZZZT", 100.0, date(2026, 12, 1), [])
    seed(db_session, 20, start=6)
    with count_selects(db_engine) as b:
        holding_of(db_session, "ZZZT", 100.0, date(2026, 12, 1), [])
    assert len(a) == len(b)  # 체결마다 결정을 lazy 로드하지 않는다
    assert len(b) <= 3
