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


def test_recompute_stores_money_and_entry_kind(db_session: Session):
    """새로 진입 → 물타기 → (다 판 뒤) 다시 새로 진입. 금액은 체결가·수수료(1달러씩) 기준."""
    import_fills(
        db_session,
        [
            pfill("buy", date(2026, 3, 2), "100", 10, "b1"),
            pfill("buy", date(2026, 3, 9), "80", 10, "b2"),  # 평단 100 아래 → 물타기
            pfill("buy", date(2026, 3, 16), "95", 10, "b3"),  # 평단 90 위 → 불타기
            pfill("sell", date(2026, 4, 1), "110", 30, "s1"),
            pfill("buy", date(2026, 4, 8), "70", 5, "b4"),  # 다 판 뒤라 새 진입
        ],
    )
    prices = PriceService(db_session, provider=FakeProvider())
    assert recompute_tickers(db_session, ["ZZZT"], prices) == []

    buys = db_session.scalars(
        select(Decision).where(Decision.side == "buy").order_by(Decision.decided_on)
    ).all()
    outcomes = [d.outcome or {} for d in buys]
    assert [(o["entry_kind"], o["prior_qty"], o["prior_return"]) for o in outcomes] == [
        ("new", 0.0, None),
        ("add_down", 10.0, -0.2),
        ("add_up", 20.0, 0.0556),
        ("new", 0.0, None),
    ]
    assert [o["invested"] for o in outcomes] == [1001.0, 801.0, 951.0, 351.0]
    # 매도 수수료 1달러는 세 lot에 수량 비율로 나뉜다
    assert [o["realized_pnl"] for o in outcomes[:3]] == [98.67, 298.67, 148.67]
    assert outcomes[3]["realized_pnl"] is None and outcomes[3]["closed_cost"] is None
    sell = db_session.scalars(select(Decision).where(Decision.side == "sell")).one()
    assert sell.outcome is not None
    assert (sell.outcome["proceeds"], sell.outcome["realized_pnl"]) == (3299.0, 546.0)

    first = [dict(d.outcome or {}) for d in buys]
    assert recompute_tickers(db_session, ["ZZZT"], prices) == []
    assert [dict(d.outcome or {}) for d in buys] == first  # 다시 돌려도 같은 값


def test_entry_kind_is_per_book(db_session: Session):
    """봇이 들고 있다고 내 첫 매수가 물타기가 되면 안 된다."""
    from app.books import ORIGIN_KEY, SCREEN

    import_fills(
        db_session,
        [
            pfill("buy", date(2026, 3, 2), "100", 10, "bot"),
            pfill("buy", date(2026, 3, 9), "80", 10, "mine"),
        ],
    )
    bot, mine = db_session.scalars(select(Decision).order_by(Decision.decided_on)).all()
    bot.context = {ORIGIN_KEY: SCREEN}
    db_session.flush()

    recompute_tickers(db_session, ["ZZZT"], PriceService(db_session, provider=FakeProvider()))
    assert (bot.outcome or {})["entry_kind"] == "new"
    assert (mine.outcome or {})["entry_kind"] == "new"


def test_entry_kind_uses_split_adjusted_prices_and_quantities(db_session: Session):
    """분할 전 체결은 지금 기준(수량 × 비율, 가격 ÷ 비율)으로 바꿔서 직전 평단·수량과 견준다.

    10주 @ $100 → 2:1 분할(평단 $50, 20주) → 10주 @ $60 은 평단 위에서 더 산 것(불타기)이다.
    원래 가격으로 견주면 $60 < $100 이라 물타기로, 원래 수량이면 직전 보유가 10주로 잘못 나온다.
    """
    import_fills(
        db_session,
        [
            pfill("buy", date(2026, 3, 2), "100", 10, "b1"),
            pfill("buy", date(2026, 3, 9), "60", 10, "b2"),
            pfill("buy", date(2026, 3, 16), "40", 10, "b3"),
        ],
    )
    prices = PriceService(db_session, provider=FakeProvider(splits=[(date(2026, 3, 5), 2.0)]))
    assert recompute_tickers(db_session, ["ZZZT"], prices) == []

    buys = db_session.scalars(
        select(Decision).where(Decision.side == "buy").order_by(Decision.decided_on)
    ).all()
    outcomes = [d.outcome or {} for d in buys]
    assert [(o["entry_kind"], o["prior_qty"], o["prior_return"]) for o in outcomes] == [
        ("new", 0.0, None),
        ("add_up", 20.0, 0.2),  # 평단 $50 → $60
        ("add_down", 30.0, -0.25),  # 평단 (20×50 + 10×60) / 30 = $53.33 → $40
    ]
    # 금액은 분할과 상관없이 실제로 낸 돈 그대로 (수수료 1달러씩)
    assert [o["invested"] for o in outcomes] == [1001.0, 601.0, 401.0]
    assert [o["plan_factor"] for o in outcomes] == [2.0, 1.0, 1.0]
