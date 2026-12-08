"""재계산(FIFO→outcome)의 멱등성과 보류 건 추적. 테스트 전용 Postgres 필요."""

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Decision, LotMatch
from app.services.importer.csv_parser import ParsedFill
from app.services.importer.pipeline import import_fills
from app.services.market.prices import PriceService
from app.services.recompute import recompute_tickers, track_skipped
from tests.fakes import FakeProvider


def pfill(side: str, day: date, price: str, qty: int, key: str) -> ParsedFill:
    return ParsedFill("ZZZT", side, day, 0, Decimal(price), Decimal(qty), Decimal("1"), key)


def _import_round_trip(db: Session) -> None:
    buy = pfill("buy", date(2026, 3, 2), "100", 10, "b1")
    sell = pfill("sell", date(2026, 4, 1), "110", 10, "s1")
    import_fills(db, [buy, sell])


def test_recompute_builds_outcomes_and_is_idempotent(db_session: Session):
    _import_round_trip(db_session)
    prices = PriceService(db_session, provider=FakeProvider())

    warnings = recompute_tickers(db_session, ["ZZZT"], prices)
    assert warnings == []
    matches = db_session.scalars(select(LotMatch)).all()
    assert len(matches) == 1 and float(matches[0].quantity) == 10.0

    buy = db_session.scalars(select(Decision).where(Decision.side == "buy")).one()
    sell = db_session.scalars(select(Decision).where(Decision.side == "sell")).one()
    assert buy.outcome is not None and buy.outcome["status"] == "closed"
    assert buy.outcome["win"] is True  # 100 → 110 매도
    assert buy.context is not None and "ret_20d" in buy.context  # 결정 시점 지표도 채워짐
    assert sell.outcome is not None
    assert sell.outcome["post_exit_spy_20d"] is not None  # SPY 조정 변형용 데이터 적재
    first = (dict(buy.outcome), dict(sell.outcome))

    # 두 번 돌려도 결과가 같고 LotMatch가 불어나지 않는다
    assert recompute_tickers(db_session, ["ZZZT"], prices) == []
    assert (db_session.scalar(select(func.count()).select_from(LotMatch)) or 0) == 1
    assert (dict(buy.outcome), dict(sell.outcome)) == first


def test_unmatched_sell_warns_but_still_computes(db_session: Session):
    import_fills(db_session, [pfill("sell", date(2026, 3, 2), "100", 5, "only-sell")])
    warnings = recompute_tickers(db_session, ["ZZZT"], PriceService(db_session, FakeProvider()))
    assert any("매수 기록 없이" in w for w in warnings)


def test_track_skipped_records_what_if(db_session: Session):
    d = Decision(
        ticker="ZZZT",
        side="buy",
        source="consult",
        decided_on=date(2026, 3, 2),
        reason_tags=[],
        similar_ids=[],
        user_action="skipped",
        verdict="against",
    )
    db_session.add(d)
    db_session.flush()

    assert track_skipped(db_session, PriceService(db_session, FakeProvider())) == []
    assert d.outcome is not None and d.outcome["status"] == "skipped"
    assert d.outcome["fwd_20d"] is not None  # '샀다면' 20거래일 수익률
    assert d.outcome["tracking_done"] is True  # 60거래일 넘게 지난 건
