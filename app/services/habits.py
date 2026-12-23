"""매매 습관을 가르는 기준 (순수 함수): 어떻게 들어갔나 · 얼마나 들고 있었나 · 얼마나 크게 샀나.

승률만 보면 '작게 여러 번 벌고, 오래 버틴 큰 포지션에서 크게 잃는' 습관이 안 보인다.
여기서는 묶는 기준만 정하고, 집계는 리포트(`report.py`)와 보유 점검(`watch.py`)이 한다.
판정 엔진(similarity·verdict)은 이 모듈을 쓰지 않는다.
"""

import statistics
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from app.services.engine.case import Case
from app.services.engine.verdict import Stats, stats
from app.services.position import PricedFill

# ---- 진입 방식: 살 때 이미 들고 있었나, 들고 있었다면 평단보다 싸게 샀나 ----

NEW, ADD_DOWN, ADD_UP = "new", "add_down", "add_up"
ENTRY_LABELS: dict[str, str] = {NEW: "새로 진입", ADD_DOWN: "물타기", ADD_UP: "불타기"}
# 문장에 넣을 때 ("물타기로 산 매매 12건 중 3건 수익")
ENTRY_PHRASES: dict[str, str] = {
    NEW: "새로 들어간",
    ADD_DOWN: "물타기로 산",
    ADD_UP: "불타기로 산",
}


@dataclass(frozen=True)
class EntryState:
    """매수 체결 직전의 보유 상태 (아직 안 팔린 lot 기준)."""

    prior_qty: Decimal
    prior_avg_cost: Decimal | None  # 들고 있던 게 없으면 None


@dataclass
class EntryWalk:
    states: dict[int, EntryState] = field(default_factory=dict)  # 매수 체결 id → 직전 상태
    open_qty: dict[int, Decimal] = field(default_factory=dict)  # 다 걷고 난 뒤 매수 체결별 잔량


def walk_entries(fills: Iterable[PricedFill]) -> EntryWalk:
    """한 장부·한 티커의 체결을 FIFO 순서로 걸으며 매수마다 직전 보유 수량·평단을 남긴다.

    정렬과 lot 소진은 `importer.fifo.match_fifo`와 같다: (체결일, seq, id) 순서로,
    매도는 가장 오래된 lot부터 줄인다. 짝 없는 매도 수량은 버린다.
    """
    walk = EntryWalk()
    lots: deque[list] = deque()  # [buy_id, 단가, 남은 수량]

    for f in sorted(fills, key=lambda f: (f.trade_date, f.seq, f.id)):
        if f.side == "buy":
            qty = sum((lot[2] for lot in lots), Decimal(0))
            cost = sum((lot[1] * lot[2] for lot in lots), Decimal(0))
            walk.states[f.id] = EntryState(qty, cost / qty if qty > 0 else None)
            lots.append([f.id, f.price, f.quantity])
            walk.open_qty[f.id] = f.quantity
            continue

        remaining = f.quantity
        while remaining > 0 and lots:
            lot = lots[0]
            take = min(lot[2], remaining)
            lot[2] -= take
            walk.open_qty[lot[0]] = lot[2]
            remaining -= take
            if lot[2] == 0:
                lots.popleft()

    return walk


def entry_kind(state: EntryState, price: Decimal) -> str:
    """new: 들고 있던 게 없음 · add_down: 평단보다 싸게 추가(물타기) · add_up: 그 밖(불타기)."""
    if state.prior_avg_cost is None:
        return NEW
    return ADD_DOWN if price < state.prior_avg_cost else ADD_UP


def prior_return(state: EntryState, price: Decimal) -> float | None:
    """추가 매수 가격이 직전 평단 대비 얼마나 위·아래였나. 새 진입이면 None."""
    if state.prior_avg_cost is None:
        return None
    return round(float(price / state.prior_avg_cost - 1), 4)


def first_buy(fills: Iterable[PricedFill]) -> PricedFill | None:
    """결정 하나에 묶인 체결 중 FIFO 순서로 첫 매수. 진입 방식은 이 체결로 정한다."""
    buys = [f for f in fills if f.side == "buy"]
    return min(buys, key=lambda f: (f.trade_date, f.seq, f.id), default=None)


# ---- 보유 기간: 첫 매수부터 마지막 매도까지 달력 일수 (Case.holding_days) ----


@dataclass(frozen=True)
class HoldBucket:
    key: str
    label: str  # 표의 줄 이름
    phrase: str  # 문장에 넣을 때 ("31일 넘게 든 매매 20건 중 5건 수익")
    max_days: int | None  # 이 일수까지. None이면 끝없이


HOLD_BUCKETS: tuple[HoldBucket, ...] = (
    HoldBucket("d0", "당일", "산 날 바로 판", 0),
    HoldBucket("d1_3", "1~3일", "1~3일 든", 3),
    HoldBucket("d4_10", "4~10일", "4~10일 든", 10),
    HoldBucket("d11_30", "11~30일", "11~30일 든", 30),
    HoldBucket("d31", "31일 넘게", "31일 넘게 든", None),
)


def hold_bucket(days: int) -> HoldBucket:
    return next(b for b in HOLD_BUCKETS if b.max_days is None or days <= b.max_days)


def by_hold(cases: Iterable[Case]) -> dict[str, list[Case]]:
    """보유 기간 구간별로 묶는다. 키 순서는 HOLD_BUCKETS(짧은 것부터), 빈 구간도 넣는다."""
    groups: dict[str, list[Case]] = {b.key: [] for b in HOLD_BUCKETS}
    for c in cases:
        if c.holding_days is not None:
            groups[hold_bucket(c.holding_days).key].append(c)
    return groups


def hold_profile(closed: Iterable[Case]) -> dict[str, Stats]:
    """청산된 매수의 보유 기간 구간별 성적 (구간 key → Stats, 빈 구간은 n=0).

    보유 점검이 '이만큼 든 내 매매는 어땠나'를 볼 때 `profile[hold_bucket(보유일).key]`로 찾는다.
    """
    return {key: stats(members) for key, members in by_hold(closed).items()}


def hold_record(closed: Iterable[Case], days: int) -> tuple[str, Stats]:
    """days일 든 매매가 속하는 구간의 이름과, 그 구간에서 끝난 청산 매수의 성적.

    한 건만 볼 때 쓴다. 보유 종목 여러 개를 돌 때는 `hold_profile`을 한 번 만들어 두고 찾는다.
    """
    bucket = hold_bucket(days)
    return bucket.label, hold_profile(closed)[bucket.key]


# ---- 매수 금액: 내 매매 안에서 상대적으로 작게/크게 들어간 것 ----

SIZE_MIN_CASES = 8  # 이보다 적으면 사분위가 한두 건이라 나누지 않는다
SMALL, MID, LARGE = "small", "mid", "large"
SIZE_LABELS: dict[str, str] = {
    SMALL: "작게 (하위 25%)",
    MID: "보통",
    LARGE: "크게 (상위 25%)",
}


def by_size(cases: Sequence[Case]) -> dict[str, list[Case]]:
    """매수 금액(invested) 사분위로 묶는다: 하위 25% 이하 / 가운데 / 상위 25% 이상.

    금액이 있는 매매가 SIZE_MIN_CASES 미만이거나 금액이 모두 비슷해 경계가 겹치면 {}.
    """
    sized = [c for c in cases if c.invested is not None]
    if len(sized) < SIZE_MIN_CASES:
        return {}
    low, _, high = statistics.quantiles((c.invested or 0.0 for c in sized), n=4, method="inclusive")
    if low >= high:
        return {}
    groups: dict[str, list[Case]] = {SMALL: [], MID: [], LARGE: []}
    for c in sized:
        amount = c.invested or 0.0
        groups[SMALL if amount <= low else LARGE if amount >= high else MID].append(c)
    return groups
