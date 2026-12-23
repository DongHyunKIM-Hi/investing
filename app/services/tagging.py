"""이유가 비어 있는 결정 찾기·줄 세우기. 홈 카드·이유 태깅 화면·매매 기록·주간 회고가 같이 쓴다.

진행 중인 상담(판정 전)은 아직 이유를 적는 중이므로 '미태깅'으로 세지 않는다.

줄은 기본이 '손익 큰 순': 실현 손익(달러)의 크기가 큰 매매부터 보여 준다. 수백 건의 작은 단타를
지나야 손익 대부분을 만든 몇 건에 닿는 일이 없게 하려는 것이다. 이유는 사용자의 기억이므로 여기서
추정하거나 미리 채우지 않는다 — 순서와 진행률만 계산한다.
"""

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, NamedTuple

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from app.books import MINE
from app.models import Decision
from app.services.engine.case import UNKNOWN

IMPACT = "impact"  # 실현 손익의 크기가 큰 순 (같으면 최근 순)
RECENT = "recent"  # 최근 순
ORDERS = (IMPACT, RECENT)
QUEUE_PAGE = 30
TOP_N = 10  # "위에서부터 몇 건만 적어도"의 몇 건


def realized_pnl(outcome: Mapping[str, Any] | None) -> float | None:
    """결과에 적힌 실현 손익(달러). 재계산 전이라 키가 없거나 숫자가 아니면 None."""
    pnl = (outcome or {}).get("realized_pnl")
    if isinstance(pnl, bool) or not isinstance(pnl, int | float) or not math.isfinite(pnl):
        return None
    return float(pnl)


def impact_of(outcome: Mapping[str, Any] | None) -> float:
    """그 매매가 손익에 미친 크기: 번 돈이든 잃은 돈이든 절댓값. 청산 전이면 0."""
    pnl = realized_pnl(outcome)
    return abs(pnl) if pnl is not None else 0.0


def has_impact(rows: Iterable[Any]) -> bool:
    """손익 큰 순으로 세울 거리가 있나. 실현 손익이 하나도 없으면 그 순서는 최근 순과 똑같다.

    재계산 전(키가 아직 없음)이나 보유 중인 매수만 남았을 때 화면이 '손익 큰 순'이라고 말하지 않게
    하는 데 쓴다. 행은 outcome만 있으면 된다.
    """
    return any(impact_of(row.outcome) > 0 for row in rows)


def order_key(
    outcome: Mapping[str, Any] | None, decided_on: date, decision_id: int, order: str = IMPACT
) -> tuple[float, ...]:
    """오름차순으로 정렬하면 화면 순서가 되는 키."""
    recent = (-decided_on.toordinal(), -decision_id)
    return recent if order == RECENT else (-impact_of(outcome), *recent)


def _row_key(row: Any, order: str) -> tuple[float, ...]:
    return order_key(row.outcome, row.decided_on, row.id, order)


def ranked[T](rows: Iterable[T], order: str = IMPACT, after: object | None = None) -> list[T]:
    """줄 세우기. 행은 id·decided_on·outcome만 있으면 된다. after를 주면 그 바로 뒤부터.

    after는 줄에 없어도 된다 — 방금 태깅해서 줄에서 빠진 카드 뒤로 이어 갈 때 쓴다. 쪽 번호로
    넘기면 앞쪽을 태깅한 만큼 줄이 당겨져 그만큼을 건너뛰게 된다.
    """
    line = sorted(rows, key=lambda row: _row_key(row, order))
    if after is None:
        return line
    edge = _row_key(after, order)
    return [row for row in line if _row_key(row, order) > edge]


class PnlRow(NamedTuple):
    """청산한 매수 1건: 실현 손익, 태깅 화면에서 저장했나, '기억 안 남' 말고 이유가 있나."""

    pnl: float | None
    tagged: bool
    reasoned: bool


@dataclass(frozen=True)
class Coverage:
    """청산한 매수의 손익 크기(Σ|손익|) 중 이유가 적힌 매매가 차지하는 몫."""

    n: int = 0  # 청산한 매수 (실현 손익이 계산된 것)
    reasoned: int = 0  # 그중 이유가 적힌 수
    # '기억 안 남'만 고르거나 이유 없이 저장한 수 — 설명한 것으로 치지 않는다
    unknown: int = 0
    total: float = 0.0
    explained: float = 0.0
    top_n: int = 0  # 아직 이유가 비어 있는 것 중 손익이 큰 몇 건 (최대 TOP_N)
    top_add: float = 0.0  # 그 몇 건의 손익 크기

    @property
    def share(self) -> float | None:
        return self.explained / self.total if self.total else None

    @property
    def share_with_top(self) -> float | None:
        """위 top_n건에 이유를 적으면 도달하는 몫."""
        return (self.explained + self.top_add) / self.total if self.total else None


def coverage(rows: Iterable[PnlRow], top: int = TOP_N) -> Coverage:
    """순수 함수. 실현 손익이 없는 행은 뺀다.

    '기억 안 남'만 고르고 저장한 매매는 리포트(이유별 성적)와 같은 기준으로 설명한 것에 넣지 않는다.
    """
    known = [r for r in rows if r.pnl is not None]
    sizes = [(abs(r.pnl or 0.0), r) for r in known]
    waiting = sorted((size for size, r in sizes if not r.tagged), reverse=True)[:top]
    return Coverage(
        n=len(known),
        reasoned=sum(1 for r in known if r.tagged and r.reasoned),
        unknown=sum(1 for r in known if r.tagged and not r.reasoned),
        total=sum(size for size, _ in sizes),
        explained=sum(size for size, r in sizes if r.tagged and r.reasoned),
        top_n=len(waiting),
        top_add=sum(waiting),
    )


def top_is_first(cards: Sequence[Any], cov: Coverage) -> bool:
    """화면 맨 위 cov.top_n장이 진행률의 '손익이 큰 몇 건'과 같은 매매인가.

    진행률은 청산한 매수만 세는데 줄에는 매도와 일부만 청산한 매수도 섞여 있다. 맨 위 카드들이
    정말 그 몇 건일 때만 "위에서부터 N건만 적어도"라고 말할 수 있다. 행은 side·outcome만 본다.
    """
    lead = cards[: cov.top_n]
    if not cov.top_add or len(lead) < cov.top_n:
        return False
    if any(d.side != "buy" or (d.outcome or {}).get("status") != "closed" for d in lead):
        return False
    return math.isclose(sum(impact_of(d.outcome) for d in lead), cov.top_add, rel_tol=1e-9)


def untagged_filter() -> ColumnElement[bool]:
    return (
        Decision.tagged_at.is_(None)
        & (Decision.book == MINE)
        & or_(Decision.source != "consult", Decision.verdict.is_not(None))
    )


def count_untagged(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(Decision).where(untagged_filter())) or 0


def next_untagged(db: Session) -> Decision | None:
    """이유가 비어 있는 결정 중 손익이 가장 큰 것 하나 (홈·저장 뒤 이어서 태깅할 카드).

    순서를 정하는 데 필요한 열만 읽고, 고른 한 건만 통째로 가져온다.
    """
    rows = db.execute(
        select(Decision.id, Decision.decided_on, Decision.outcome).where(untagged_filter())
    ).all()
    if not rows:
        return None
    first = min(rows, key=lambda r: order_key(r.outcome, r.decided_on, r.id))
    return db.get(Decision, first.id)


@dataclass(frozen=True)
class QueuePage:
    cards: list[Decision]
    total: int  # 필터에 맞는 미태깅 결정 수
    rest: int  # 이 화면 뒤로 남은 수
    tickers: list[str]  # 미태깅 결정이 있는 종목 (필터 선택지)
    has_pnl: bool = False  # 필터에 맞는 결정 중 실현 손익이 있는 게 있나 (없으면 최근 순과 같다)
    any_pnl: bool = False  # 필터와 상관없이 줄 전체에서


def queue_page(
    db: Session,
    order: str = IMPACT,
    side: str | None = None,
    ticker: str | None = None,
    after_id: int | None = None,
    size: int = QUEUE_PAGE,
) -> QueuePage:
    """이유 태깅 화면 한 쪽. 미태깅 결정은 수백 건 수준이라 한 번에 읽어 파이썬에서 줄 세운다."""
    rows = db.scalars(select(Decision).where(untagged_filter())).all()
    picked = [
        d
        for d in rows
        if (side is None or d.side == side) and (ticker is None or d.ticker == ticker)
    ]
    after = db.get(Decision, after_id) if after_id is not None else None
    line = ranked(picked, order, after)
    return QueuePage(
        cards=line[:size],
        total=len(picked),
        rest=max(len(line) - size, 0),
        tickers=sorted({d.ticker for d in rows}),
        has_pnl=has_impact(picked),
        any_pnl=has_impact(rows),
    )


def tag_coverage(db: Session) -> Coverage:
    """내 거래 장부의 청산한 매수로 본 진행률. 매도는 같은 돈을 두 번 세게 되므로 넣지 않는다."""
    rows = db.execute(
        select(Decision.outcome, Decision.tagged_at, Decision.reason_tags).where(
            Decision.book == MINE,
            Decision.side == "buy",
            Decision.outcome["status"].as_string() == "closed",
        )
    ).all()
    return coverage(
        PnlRow(
            pnl=realized_pnl(outcome),
            tagged=tagged_at is not None,
            reasoned=any(t != UNKNOWN for t in tags or []),
        )
        for outcome, tagged_at, tags in rows
    )
