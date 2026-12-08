"""SQLite 모드(로컬 배포판) — Postgres 없이 방언 민감 지점이 전부 도는지.

Money(TEXT 저장) · JSON 질의(/trades 상태 필터) · 시세 upsert · 가져오기→재계산 전체 경로.
Postgres 쪽 동작은 기존 *_db.py 테스트가 그대로 지킨다.
"""

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db import Base, get_db, make_engine
from app.main import app
from app.models import Decision, Fill, PriceCoverage
from app.services.importer.csv_parser import ParsedFill
from app.services.importer.pipeline import import_fills
from app.services.market.prices import PriceService
from app.services.recompute import recompute_tickers
from tests.conftest import _patch_auth, login
from tests.fakes import FakeProvider


@pytest.fixture
def sqlite_session(tmp_path: Path) -> Iterator[Session]:
    engine = make_engine(f"sqlite:///{tmp_path}/ggeol.db")
    Base.metadata.create_all(engine)  # 로컬 배포판과 같은 경로: 첫 실행이 곧 스키마 생성
    maker = sessionmaker(engine, expire_on_commit=False)
    with maker() as session:
        yield session
    engine.dispose()


@pytest.fixture
def sqlite_client(monkeypatch: pytest.MonkeyPatch, sqlite_session: Session) -> Iterator[TestClient]:
    _patch_auth(monkeypatch)
    app.dependency_overrides[get_db] = lambda: sqlite_session
    try:
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c
    finally:
        app.dependency_overrides.pop(get_db, None)


def pfill(side: str, day: date, price: str, qty: str, key: str) -> ParsedFill:
    return ParsedFill("ZZZT", side, day, 0, Decimal(price), Decimal(qty), Decimal("1"), key)


def test_money_keeps_decimal_precision(sqlite_session: Session):
    """SQLite의 REAL 저장이면 0.3이 0.29999…가 된다 — TEXT 저장으로 Decimal을 보존한다."""
    sqlite_session.add(
        Fill(
            ticker="ZZZT",
            side="buy",
            trade_date=date(2026, 3, 2),
            price=Decimal("123.456789"),
            quantity=Decimal("0.3"),
            dedup_key="m1",
        )
    )
    sqlite_session.flush()
    sqlite_session.expire_all()  # 캐시가 아니라 DB에서 다시 읽게
    got = sqlite_session.scalars(select(Fill)).one()
    assert isinstance(got.price, Decimal) and got.price == Decimal("123.456789")
    assert got.quantity == Decimal("0.3")


def test_import_and_recompute_roundtrip(sqlite_session: Session):
    buy = pfill("buy", date(2026, 3, 2), "100", "10", "b1")
    sell = pfill("sell", date(2026, 4, 1), "110", "10", "s1")
    import_fills(sqlite_session, [buy, sell])
    prices = PriceService(sqlite_session, provider=FakeProvider())
    assert recompute_tickers(sqlite_session, ["ZZZT"], prices) == []
    buy = sqlite_session.scalars(select(Decision).where(Decision.side == "buy")).one()
    assert buy.outcome is not None and buy.outcome["status"] == "closed"
    assert buy.outcome["win"] is True


def test_price_upsert_overlapping(sqlite_session: Session):
    prices = PriceService(sqlite_session, provider=FakeProvider())
    first = prices.bars("ZZZT", date(2026, 1, 5), date(2026, 2, 27))
    cov = sqlite_session.get(PriceCoverage, "ZZZT")
    assert cov is not None
    sqlite_session.delete(cov)  # 커버리지를 잃어도 겹쳐 받는 upsert가 안전해야 한다
    sqlite_session.flush()
    again = PriceService(sqlite_session, provider=FakeProvider()).bars(
        "ZZZT", date(2026, 1, 5), date(2026, 2, 27)
    )
    assert len(again) == len(first) > 0


def test_trades_status_filter_via_json(sqlite_client: TestClient, sqlite_session: Session):
    def decision(ticker: str, outcome: dict | None) -> Decision:
        return Decision(
            ticker=ticker,
            side="buy",
            source="csv",
            decided_on=date(2026, 3, 2),
            reason_tags=[],
            similar_ids=[],
            outcome=outcome,
        )

    sqlite_session.add_all(
        [
            decision("AAA", {"status": "closed"}),
            decision("BBB", {"status": "open"}),
            decision("CCC", None),
        ]
    )
    sqlite_session.flush()
    login(sqlite_client)
    assert "결정 3건" in sqlite_client.get("/trades").text
    assert "결정 1건" in sqlite_client.get("/trades", params={"status": "closed"}).text
