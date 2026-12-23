"""보유 종목 목록 + 계획 점검 (DB 읽기). 화면(/positions)과 매일 돌리는 CLI가 같이 쓴다."""

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.books import MINE, SCREEN
from app.models import Decision, Fill
from app.services.consult import holding_of
from app.services.engine.case import case_from_decision
from app.services.engine.verdict import Stats
from app.services.habits import hold_profile
from app.services.market.prices import PriceService
from app.services.watch import Watch, check_position, sort_watches


def closed_hold_profile(db: Session, book: str = MINE) -> dict[str, Stats]:
    """그 장부에서 청산된 매수의 보유 기간 구간별 성적 (보유 점검의 습관 알림 재료)."""
    rows = db.scalars(
        select(Decision).where(
            Decision.side == "buy", Decision.outcome.is_not(None), Decision.book == book
        )
    ).all()
    cases = [case_from_decision(d) for d in rows if d.outcome]
    return hold_profile(c for c in cases if c.win is not None)


def watches(db: Session, prices: PriceService, today: date, book: str = MINE) -> list[Watch]:
    """지금 보유 중인 종목마다 계획 점검 결과. 시세는 캐시만 쓴다. book으로 봇 보유를 볼 수 있다."""
    tickers = db.scalars(select(Fill.ticker).distinct().order_by(Fill.ticker)).all()
    out: list[Watch] = []
    profile: dict[str, Stats] | None = None  # 보유 종목이 있을 때만 한 번 읽는다
    for ticker in tickers:
        last = prices.last_bar(ticker)
        splits = prices.cached_splits(ticker)
        pos = holding_of(db, ticker, last[1] if last else None, today, splits, book)
        if not pos:
            continue
        if profile is None:
            profile = closed_hold_profile(db, book)
        out.append(
            check_position(
                ticker=ticker,
                quantity=pos["position_qty"],
                avg_cost=pos["avg_cost"],
                opened_on=date.fromisoformat(pos["opened_on"]),
                last_close=last[1] if last else None,
                as_of=last[0] if last else None,
                plan=pos.get("buy_plan"),
                today=today,
                hold_profile=profile,
                whose="봇" if book == SCREEN else "내",
            )
        )
    return sort_watches(out)
