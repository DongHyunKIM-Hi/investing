"""유사 전적 → 승률·판정, 그리고 "이런 상황에서 당신은" 패턴 통계."""

import math
import statistics
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from app.services.engine.case import Case
from app.services.engine.similarity import Match
from app.taxonomy import BUY_REASONS, EMOTIONS, SELL_REASONS

# Beta(2, 2) 사전분포: 표본이 적으면 승률을 50% 쪽으로 당긴다
PRIOR = 2.0
MIN_SAMPLES = 3
Z80 = 1.2816  # 80% 구간
EARLY_EXIT = 0.05  # 판 뒤 20일간 이만큼 더 오르면 '너무 일찍 판' 것으로 본다
# 판정 임계값. 보정 승률이 RECOMMEND_P 이상이고 보통(중앙값) 수익이면 추천,
# AGAINST_P 이하이거나 보통 AGAINST_MEDIAN 넘게 손실이면 비추천. scripts/tune.py 로 재검토
RECOMMEND_P = 0.6
AGAINST_P = 0.4
AGAINST_MEDIAN = -0.05

VERDICTS: dict[str, str] = {
    "recommend": "추천",
    "caution": "신중",
    "against": "비추천",
    "insufficient": "데이터 부족",
}


@dataclass(frozen=True)
class Thresholds:
    """판정 규칙 상수 묶음. tune.py가 변형을 비교할 때 주입한다 (모듈 상수를 바꾸지 않게)."""

    recommend_p: float = RECOMMEND_P
    against_p: float = AGAINST_P
    against_median: float = AGAINST_MEDIAN
    prior: float = PRIOR
    min_samples: int = MIN_SAMPLES


DEFAULT_RULES = Thresholds()


@dataclass(frozen=True)
class Stats:
    n: int
    wins: int
    win_rate: float | None  # 단순 승률 (wins / n)
    avg_return: float | None
    # 테마주는 한두 건의 대박이 평균을 끌어올리므로 '보통 어땠는지'는 중앙값으로 본다
    median_return: float | None


@dataclass(frozen=True)
class Verdict:
    label: str
    n: int  # 유사 사례 수
    n_eff: float  # 유사도 가중 표본 수
    win_prob: float  # 스무딩된 승률
    ci_low: float
    ci_high: float
    raw: Stats  # 가중치 없는 단순 집계 (화면에 "N건 중 M건"으로 표시)
    avg_return: float | None  # 이하 유사도 가중 평균
    avg_excess: float | None
    avg_max_dd: float | None
    early_exit_rate: float | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _mean(values: Iterable[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


def median(values: Iterable[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return statistics.median(vals) if vals else None


def _wmean(pairs: Iterable[tuple[float | None, float]]) -> float | None:
    pairs = [(v, w) for v, w in pairs if v is not None]
    total = sum(w for _, w in pairs)
    return sum(v * w for v, w in pairs) / total if total else None


def stats(cases: Sequence[Case]) -> Stats:
    wins = sum(1 for c in cases if c.win)
    return Stats(
        n=len(cases),
        wins=wins,
        win_rate=wins / len(cases) if cases else None,
        avg_return=_mean(c.ret for c in cases),
        median_return=median(c.ret for c in cases),
    )


def smoothed_win_prob(wins: float, n: float, prior: float = PRIOR) -> tuple[float, float, float]:
    """(사후 평균, 80% 하한, 80% 상한). 구간은 베타분포의 정규 근사."""
    a, b = prior + wins, prior + (n - wins)
    mean = a / (a + b)
    sd = math.sqrt(a * b / ((a + b) ** 2 * (a + b + 1)))
    return mean, max(0.0, mean - Z80 * sd), min(1.0, mean + Z80 * sd)


def decide(matches: Sequence[Match], rules: Thresholds = DEFAULT_RULES) -> Verdict:
    cases = [m.case for m in matches]
    n_eff = sum(m.similarity for m in matches)
    w_wins = sum(m.similarity for m in matches if m.case.win)
    p, lo, hi = smoothed_win_prob(w_wins, n_eff, rules.prior)
    avg_ret = _wmean((m.case.ret, m.similarity) for m in matches)
    raw = stats(cases)
    typical = raw.median_return

    exits = [c.post_exit_20d for c in cases if c.post_exit_20d is not None]
    early = sum(1 for v in exits if v > EARLY_EXIT) / len(exits) if exits else None

    if len(matches) < rules.min_samples:
        label = "insufficient"
    elif p >= rules.recommend_p and (typical or 0) > 0:
        label = "recommend"
    elif p <= rules.against_p or (typical is not None and typical <= rules.against_median):
        label = "against"
    else:
        label = "caution"

    return Verdict(
        label=label,
        n=len(matches),
        n_eff=round(n_eff, 2),
        win_prob=round(p, 4),
        ci_low=round(lo, 4),
        ci_high=round(hi, 4),
        raw=raw,
        avg_return=avg_ret,
        avg_excess=_wmean((m.case.excess, m.similarity) for m in matches),
        avg_max_dd=_wmean((m.case.max_dd, m.similarity) for m in matches),
        early_exit_rate=early,
    )


# ---- 패턴: 지금 결정과 같은 '조건'을 가진 과거 매매 전체의 성적 ----

Ctx = Mapping[str, Any]


def _ge(key: str, x: float) -> Callable[[Ctx], bool]:
    return lambda c: c.get(key) is not None and c[key] >= x


def _le(key: str, x: float) -> Callable[[Ctx], bool]:
    return lambda c: c.get(key) is not None and c[key] <= x


SITUATIONS: dict[str, tuple[str, Callable[[Ctx], bool]]] = {
    "surge_5d": ("직전 5일 +15% 이상 급등한 뒤", _ge("ret_5d", 0.15)),
    "surge_20d": ("직전 20일 +40% 이상 오른 뒤", _ge("ret_20d", 0.40)),
    "near_high": ("52주 고점 근처(-5% 이내)에서", _ge("from_52w_high", -0.05)),
    "deep_dip": ("52주 고점 대비 -40% 이상 빠진 뒤", _le("from_52w_high", -0.40)),
    "overbought": ("RSI 70 이상 과열 구간에서", _ge("rsi14", 70)),
    "oversold": ("RSI 30 이하 과매도 구간에서", _le("rsi14", 30)),
    "weak_market": ("시장(SPY)이 200일선 아래일 때", _le("spy_vs_ma200", 0)),
}


@dataclass(frozen=True)
class Pattern:
    kind: str  # tag | emotion | situation | position | ticker | plan | mode | hold | entry
    key: str
    label: str
    stats: Stats
    side: str = "buy"  # sell이면 wins = 잘 판 매도(판 뒤 안 오름)

    @property
    def sentence(self) -> str:
        s = self.stats
        verb = "산" if self.side == "buy" else "판"
        subject = {
            "tag": f"'{self.label}' 이유로 {verb}",
            "emotion": f"'{self.label}' 상태로 {verb}",
            "situation": f"{self.label} {verb}",
            "position": f"{self.label} {verb}",
            "ticker": f"{self.label}을(를) {verb}",
            "plan": self.label,
            "mode": self.label.removesuffix(" 매매"),
            # 리포트의 습관 묶음(app/services/habits.py): label이 "31일 넘게 든"·"물타기로 산"
            "hold": self.label,
            "entry": self.label,
        }[self.kind]
        if self.side == "sell":
            # 매도의 ret은 -(판 뒤 20일 수익률)이므로 부호를 되돌려 보여 준다
            post = ""
            if s.median_return is not None:
                post = f", 판 뒤 20일 중앙값 {-s.median_return * 100:+.1f}%"
            return f"{subject} 매도 {s.n}건 중 {s.n - s.wins}건은 판 뒤 더 올랐어요{post}"
        avg = ""
        if s.median_return is not None and s.avg_return is not None:
            avg = f", 중앙값 {s.median_return * 100:+.1f}% (평균 {s.avg_return * 100:+.1f}%)"
        return f"{subject} 매매 {s.n}건 중 {s.wins}건 수익{avg}"

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "sentence": self.sentence}


# 매도만: 팔 때 포지션 손익 구간
POSITIONS: dict[str, tuple[str, Callable[[Ctx], bool]]] = {
    "in_loss": (
        "손실 중에",
        lambda c: c.get("position_return") is not None and c["position_return"] < 0,
    ),
    "small_gain": (
        "수익 0~20% 구간에서",
        lambda c: c.get("position_return") is not None and 0 <= c["position_return"] < 0.2,
    ),
    "big_gain": ("+20% 넘게 수익 중에", _ge("position_return", 0.2)),
}


def patterns(query: Case, history: Iterable[Case], min_n: int = MIN_SAMPLES) -> list[Pattern]:
    """query와 같은 쪽(매수/매도) 과거 결정 중 같은 조건을 가진 것들의 성적.

    min_n은 판정의 최소 표본(MIN_SAMPLES)과 같다 — "2건 중 0건 수익(승률 0%)" 같은
    표본 미달 문장이 화면에 뜨지 않게.
    """
    past = [
        c
        for c in history
        if c.id != query.id
        and c.side == query.side
        and c.book == query.book
        and c.resolved_before(query.decided_on)
    ]
    reasons = BUY_REASONS if query.side == "buy" else SELL_REASONS
    found: list[Pattern] = []

    def add(kind: str, key: str, label: str, members: list[Case]) -> None:
        if len(members) >= min_n:
            found.append(Pattern(kind, key, label, stats(members), query.side))

    for tag in sorted(query.tags):
        add("tag", tag, reasons.get(tag, tag), [c for c in past if tag in c.tags])
    if query.emotion:
        label = EMOTIONS.get(query.emotion, query.emotion)
        add("emotion", query.emotion, label, [c for c in past if c.emotion == query.emotion])
    for key, (label, test) in SITUATIONS.items():
        if test(query.context):
            add("situation", key, label, [c for c in past if test(c.context)])
    if query.side == "sell":
        for key, (label, test) in POSITIONS.items():
            if test(query.context):
                add("position", key, label, [c for c in past if test(c.context)])
    add("ticker", query.ticker, query.ticker, [c for c in past if c.ticker == query.ticker])

    # 승률이 극단적인(나쁜 쪽 먼저) 패턴이 위로
    found.sort(key=lambda p: (p.stats.win_rate or 0, -p.stats.n))
    return found
