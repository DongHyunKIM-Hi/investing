"""티커 단위로 FIFO 매칭, 결정 시점 상황(context), 결과(outcome)를 다시 계산한다.

보류한 상담 결정은 체결이 없으므로 track_skipped로 따로 '샀다면' 결과를 추적한다.
"""

import logging
from collections import defaultdict
from collections.abc import Iterable
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, selectinload

from app.models import Decision, Fill, LotMatch
from app.services.habits import EntryState, entry_kind, first_buy, prior_return, walk_entries
from app.services.importer.fifo import FillIn, match_fifo
from app.services.importer.splits import split_factor
from app.services.market.prices import BENCHMARK, PriceService
from app.services.market.snapshot import build_snapshot
from app.services.outcomes import FillLite, Leg, buy_outcome, sell_outcome, skip_outcome
from app.services.position import PricedFill

log = logging.getLogger(__name__)
LOOKBACK = timedelta(days=400)  # 200일선·52주 고점 계산용


def recompute_tickers(db: Session, tickers: Iterable[str], prices: PriceService) -> list[str]:
    """반환값: 실패한 티커에 대한 경고 메시지."""
    warnings: list[str] = []
    for ticker in sorted(set(tickers)):
        try:
            warnings.extend(_recompute_ticker(db, ticker, prices))
        except Exception as e:  # 시세 조회 실패 등으로 다른 티커까지 멈추지 않게
            log.exception("recompute failed: %s", ticker)
            warnings.append(f"{ticker}: 재계산 실패 ({e})")
    db.flush()
    return warnings


def _recompute_ticker(db: Session, ticker: str, prices: PriceService) -> list[str]:
    warnings: list[str] = []
    fills = db.scalars(
        select(Fill).where(Fill.ticker == ticker).options(selectinload(Fill.decision))
    ).all()
    if not fills:
        return warnings

    # 분할 전 체결은 지금 기준(수량 × 비율, 가격 ÷ 비율)으로 바꿔 계산한다. 원본 체결은 그대로
    splits = prices.splits(ticker)
    factor = {f.id: split_factor(f.trade_date, splits) for f in fills}
    adj_qty = {f.id: f.quantity * factor[f.id] for f in fills}
    # 장부마다 따로 짝짓는다: 내가 판 주식이 봇이 산 lot을 닫으면 양쪽 손익이 다 틀린다
    by_book: dict[str, list[FillIn]] = defaultdict(list)
    for f in fills:
        by_book[f.book].append(FillIn(f.id, f.side, f.trade_date, f.seq, adj_qty[f.id]))
    results = [match_fifo(rows) for rows in by_book.values()]
    matches = [m for r in results for m in r.matches]
    db.execute(delete(LotMatch).where(LotMatch.ticker == ticker))
    db.add_all(
        LotMatch(ticker=ticker, buy_fill_id=m.buy_id, sell_fill_id=m.sell_id, quantity=m.quantity)
        for m in matches
    )
    if unmatched := [q for r in results for q in r.unmatched_sells.values()]:
        qty = sum(unmatched, Decimal(0))
        warnings.append(
            f"{ticker}: 매수 기록 없이 매도된 수량 {qty.normalize()}주 (CSV 기간 이전 매수분)"
        )

    lite = {
        f.id: FillLite(f.id, f.trade_date, f.price / factor[f.id], adj_qty[f.id], f.fee)
        for f in fills
    }
    legs = [Leg(lite[m.buy_id], lite[m.sell_id], m.quantity) for m in matches]
    # 매수 직전 보유 상태(물타기·불타기 구분). 짝짓기와 같은 보정값·같은 장부 단위로 걷는다
    priced = {
        f.id: PricedFill(f.id, f.side, f.trade_date, f.seq, lite[f.id].price, adj_qty[f.id])
        for f in fills
    }
    entries = {
        fill_id: state
        for rows in by_book.values()
        for fill_id, state in walk_entries(priced[r.id] for r in rows).states.items()
    }

    start = min(f.trade_date for f in fills) - LOOKBACK
    bars = prices.bars(ticker, start, date.today())
    if bars.empty:
        return [*warnings, f"{ticker}: 시세를 찾을 수 없음 (상장폐지·티커 변경 가능성)"]
    spy = prices.bars(BENCHMARK, start, date.today())["adj_close"]

    decisions = db.scalars(
        select(Decision).where(Decision.ticker == ticker).options(selectinload(Decision.fills))
    ).all()
    for d in decisions:
        if not d.fills:
            continue
        ids = {f.id for f in d.fills}
        snap = build_snapshot(bars["adj_close"], spy, d.decided_on)
        # 상담 때 저장한 현재가·실적일 같은 항목은 남긴다
        d.context = {**(d.context or {}), **snap} if snap else d.context
        if d.side == "buy":
            d.outcome = {
                **buy_outcome(
                    [lite[i] for i in ids],
                    [leg for leg in legs if leg.buy.id in ids],
                    bars["close"],
                    bars["adj_close"],
                    spy,
                ),
                # 결정 뒤 분할 비율. 상담 때 적은 손절가를 지금 기준 가격과 비교할 때 나눈다
                "plan_factor": float(split_factor(d.decided_on, splits)),
                **_entry(first_buy(priced[i] for i in ids), entries),
            }
        else:
            d.outcome = sell_outcome(
                [lite[i] for i in ids],
                [leg for leg in legs if leg.sell.id in ids],
                bars["adj_close"],
                spy,
            )
    return warnings


def _entry(first: PricedFill | None, entries: dict[int, EntryState]) -> dict[str, Any]:
    """매수 결정의 진입 방식: 첫 매수 체결 직전에 들고 있었나, 평단보다 싸게 샀나."""
    if first is None:
        return {}
    state = entries[first.id]
    return {
        "entry_kind": entry_kind(state, first.price),
        "prior_qty": float(state.prior_qty),
        "prior_return": prior_return(state, first.price),
    }


def track_skipped(db: Session, prices: PriceService, ids: Iterable[int] | None = None) -> list[str]:
    """보류한 상담 결정의 이후 가격을 추적한다. 추적이 끝난 건(60거래일 경과)은 건너뛴다.

    ids를 주면 그 결정만 계산한다. 반환값: 실패한 결정에 대한 경고 메시지.
    """
    query = select(Decision).where(Decision.user_action == "skipped", ~Decision.fills.any())
    if ids is not None:
        query = query.where(Decision.id.in_(list(ids)))
    warnings: list[str] = []
    for d in db.scalars(query).all():
        if (d.outcome or {}).get("tracking_done"):
            continue
        try:
            bars = prices.bars(d.ticker, d.decided_on - timedelta(days=10), date.today())
        except Exception as e:
            log.exception("skip tracking failed: %s", d.ticker)
            warnings.append(f"{d.ticker} 보류 건: 시세 조회 실패 ({e})")
            continue
        if bars.empty:
            warnings.append(f"{d.ticker} 보류 건: 시세를 찾을 수 없음")
            continue
        d.outcome = skip_outcome(bars["close"], bars["adj_close"], d.decided_on)
    db.flush()
    return warnings
