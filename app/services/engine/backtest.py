"""판정 엔진 검증: 과거 각 매수 시점에 엔진이 있었다면 뭐라고 했을지, 실제 결과와 비교한다.

각 시점에는 그 이전에 청산된 매매만 보므로(find_similar의 누출 방지) 공정한 사후 검증이 된다.
"비추천" 판정을 받은 매매의 실제 승률이 "추천"보다 낮아야 엔진이 의미가 있다.
"""

import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from app.services.engine.case import Case
from app.services.engine.similarity import WEIGHTS, find_similar
from app.services.engine.verdict import VERDICTS, Stats, Verdict, decide, stats


@dataclass(frozen=True)
class BacktestRow:
    case: Case
    verdict: Verdict


def backtest(history: Sequence[Case], weights: Mapping[str, float] = WEIGHTS) -> list[BacktestRow]:
    rows = [
        BacktestRow(c, decide(find_similar(c, history, weights=weights)))
        for c in history
        if c.win is not None
    ]
    rows.sort(key=lambda r: r.case.decided_on)
    return rows


@dataclass(frozen=True)
class Score:
    """가중치 설정 하나의 성적. 판정이 나온(데이터 부족 아님) 매매만 센다."""

    judged: int  # 판정이 나온 매매 수
    total: int
    # 보정 승률 vs 실제 승패의 평균 제곱 오차 (낮을수록 좋음). 절대값은 기저 승률에 끌려다니므로
    # "동전 던지기 = 0.25" 식 해석은 틀리기 쉽다 — 해석은 bss로 한다
    brier: float | None
    spread: float | None  # 추천 승률 - 비추천 승률 (높을수록 판정이 갈라짐)
    base_rate: float | None = None  # 판정 나온 매매의 실제 승률 (BSS의 기준점)
    # Brier Skill Score = 1 - brier / (늘 기저 승률만 말했을 때의 brier).
    # 0이면 기저 승률만 말한 것과 동급, 양수면 그보다 나음, 음수면 그만도 못함
    bss: float | None = None

    @property
    def coverage(self) -> float:
        return self.judged / self.total if self.total else 0.0


def score(rows: Sequence[BacktestRow]) -> Score:
    judged = [r for r in rows if r.verdict.label != "insufficient"]
    brier = (
        sum((r.verdict.win_prob - (1.0 if r.case.win else 0.0)) ** 2 for r in judged) / len(judged)
        if judged
        else None
    )
    base_rate = sum(1 for r in judged if r.case.win) / len(judged) if judged else None
    ref = base_rate * (1 - base_rate) if base_rate is not None else None
    # 전승·전패면 기준 Brier가 0이라 BSS를 정의할 수 없다
    bss = 1 - brier / ref if brier is not None and ref else None
    by = summarize(rows)
    rec, agn = by["recommend"].win_rate, by["against"].win_rate
    spread = rec - agn if rec is not None and agn is not None else None
    return Score(
        judged=len(judged),
        total=len(rows),
        brier=brier,
        spread=spread,
        base_rate=base_rate,
        bss=bss,
    )


Metric = Callable[[Sequence[BacktestRow]], float | None]
BOOTSTRAP_B = 1000
BOOTSTRAP_LEVEL = 0.8


def _by_ticker(rows: Sequence[BacktestRow]) -> dict[str, list[BacktestRow]]:
    by: dict[str, list[BacktestRow]] = {}
    for r in rows:
        by.setdefault(r.case.ticker, []).append(r)
    return by


def _percentile_pair(vals: list[float], level: float) -> tuple[float, float]:
    vals = sorted(vals)
    k = int(len(vals) * (1 - level) / 2)
    return vals[k], vals[len(vals) - 1 - k]


def bootstrap_ci(
    rows: Sequence[BacktestRow],
    metric: Metric,
    b: int = BOOTSTRAP_B,
    level: float = BOOTSTRAP_LEVEL,
    seed: int = 0,
) -> tuple[float, float] | None:
    """티커 블록 부트스트랩 신뢰구간 (백분위법).

    같은 종목의 매매는 같은 뉴스·추세를 공유해 독립이 아니므로, 건 단위가 아니라
    티커째로 복원추출한다. metric이 None(판정 0건 등)인 리샘플은 버리고,
    절반 넘게 버려지거나 티커가 2개 미만이면 구간을 내지 않는다.
    """
    by = _by_ticker(rows)
    tickers = sorted(by)
    if len(tickers) < 2 or metric(rows) is None:
        return None
    rng = random.Random(seed)
    vals: list[float] = []
    for _ in range(b):
        sample: list[BacktestRow] = []
        for _ in tickers:
            sample.extend(by[rng.choice(tickers)])
        v = metric(sample)
        if v is not None:
            vals.append(v)
    if len(vals) < b // 2:
        return None
    return _percentile_pair(vals, level)


def paired_bootstrap_ci(
    rows_a: Sequence[BacktestRow],
    rows_b: Sequence[BacktestRow],
    metric: Metric,
    b: int = BOOTSTRAP_B,
    level: float = BOOTSTRAP_LEVEL,
    seed: int = 0,
) -> tuple[float, float] | None:
    """같은 티커 추첨을 두 변형에 적용해 metric 차이(A−B)의 신뢰구간을 본다.

    0이 구간에 들면 이 표본으로는 두 변형의 차이를 신뢰할 수 없다 — 기본값을 바꾸지 않는다
    (전환 기준 사전 등록: docs/EVALUATION.md).
    """
    by_a, by_b = _by_ticker(rows_a), _by_ticker(rows_b)
    tickers = sorted(set(by_a) | set(by_b))
    if len(tickers) < 2:
        return None
    rng = random.Random(seed)
    diffs: list[float] = []
    for _ in range(b):
        draw = [rng.choice(tickers) for _ in tickers]
        va = metric([r for t in draw for r in by_a.get(t, [])])
        vb = metric([r for t in draw for r in by_b.get(t, [])])
        if va is not None and vb is not None:
            diffs.append(va - vb)
    if len(diffs) < b // 2:
        return None
    return _percentile_pair(diffs, level)


def split_rows(
    rows: Sequence[BacktestRow], train_frac: float = 0.6
) -> tuple[list[BacktestRow], list[BacktestRow]]:
    """시간순으로 앞 train_frac / 뒤 나머지 (워크포워드용).

    경계 날짜의 매매는 전부 뒤(검증)로 보낸다 — 같은 날이 양쪽에 걸치지 않게.
    """
    ordered = sorted(rows, key=lambda r: r.case.decided_on)
    if not ordered:
        return [], []
    cut = ordered[min(int(len(ordered) * train_frac), len(ordered) - 1)].case.decided_on
    return (
        [r for r in ordered if r.case.decided_on < cut],
        [r for r in ordered if r.case.decided_on >= cut],
    )


@dataclass(frozen=True)
class CalibrationBin:
    """예측 승률 구간 하나: 이 구간으로 예측된 매매들의 실제 승률과 비교한다."""

    lo: float
    hi: float
    n: int
    predicted: float | None  # 구간에 든 판정들의 win_prob 평균
    actual: float | None  # 그 매매들의 실제 승률


CALIBRATION_BINS = 5


def calibration(rows: Sequence[BacktestRow], bins: int = CALIBRATION_BINS) -> list[CalibrationBin]:
    """승률 예측이 보정돼 있는지: 구간별로 '말한 승률'과 '실제 승률'을 나란히 본다.

    잘 보정된 엔진이라면 두 값이 비슷하다. 판정이 나온 매매만 센다.
    """
    judged = [r for r in rows if r.verdict.label != "insufficient"]
    out: list[CalibrationBin] = []
    for i in range(bins):
        lo, hi = i / bins, (i + 1) / bins
        members = [
            r
            for r in judged
            if lo <= r.verdict.win_prob < hi or (i == bins - 1 and r.verdict.win_prob == hi)
        ]
        preds = [r.verdict.win_prob for r in members]
        out.append(
            CalibrationBin(
                lo=lo,
                hi=hi,
                n=len(members),
                predicted=sum(preds) / len(preds) if preds else None,
                actual=sum(1 for r in members if r.case.win) / len(members) if members else None,
            )
        )
    return out


def summarize(rows: Sequence[BacktestRow]) -> dict[str, Stats]:
    """판정 라벨별 실제 성적. 라벨 순서는 VERDICTS 순."""
    return {label: stats([r.case for r in rows if r.verdict.label == label]) for label in VERDICTS}
