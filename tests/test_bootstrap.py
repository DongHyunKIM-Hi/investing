"""티커 블록 부트스트랩·paired CI·워크포워드 분할·Thresholds 주입·패턴 최소 표본."""

from datetime import date

from app.services.engine.backtest import (
    BacktestRow,
    bootstrap_ci,
    paired_bootstrap_ci,
    score,
    split_rows,
)
from app.services.engine.case import Case
from app.services.engine.similarity import Match
from app.services.engine.verdict import Thresholds, Verdict, decide, patterns, stats


def case(id: int, win: bool, ticker: str = "T", day: date = date(2026, 6, 1)) -> Case:
    return Case(
        id=id,
        ticker=ticker,
        decided_on=day,
        win=win,
        closed_on=date(2026, 1, 2),
        ret=0.1 if win else -0.1,
        tags=frozenset({"dip_buy"}),
    )


def row(id: int, win: bool, p: float, ticker: str, day: date = date(2026, 6, 1)) -> BacktestRow:
    verdict = Verdict(
        label="recommend",
        n=5,
        n_eff=3.0,
        win_prob=p,
        ci_low=0.0,
        ci_high=1.0,
        raw=stats([]),
        avg_return=None,
        avg_excess=None,
        avg_max_dd=None,
        early_exit_rate=None,
    )
    return BacktestRow(case(id, win, ticker, day), verdict)


def _brier(rows) -> float | None:
    return score(rows).brier


def _rows(quality: float) -> list[BacktestRow]:
    """티커 4개 × 4건. quality가 1이면 완벽한 예측, 0이면 정반대 예측."""
    out = []
    for i, t in enumerate(("AA", "BB", "CC", "DD")):
        for j in range(4):
            win = (i + j) % 2 == 0
            p = quality if win else 1 - quality
            out.append(row(i * 10 + j, win, p, t))
    return out


def test_bootstrap_ci_is_deterministic_and_bounded():
    rows = _rows(0.8)
    ci = bootstrap_ci(rows, _brier, b=200, seed=1)
    assert ci == bootstrap_ci(rows, _brier, b=200, seed=1)  # seed 고정 = 재현 가능
    assert ci is not None and 0.0 <= ci[0] <= ci[1] <= 1.0


def test_bootstrap_ci_needs_two_tickers():
    rows = [row(i, i % 2 == 0, 0.6, "AA") for i in range(6)]
    assert bootstrap_ci(rows, _brier, b=50) is None


def test_paired_ci_zero_for_identical_variants():
    rows = _rows(0.8)
    assert paired_bootstrap_ci(rows, rows, _brier, b=100) == (0.0, 0.0)


def test_paired_ci_excludes_zero_for_clear_difference():
    good, bad = _rows(1.0), _rows(0.0)  # Brier 0 vs 1 — 모든 리샘플에서 차이 -1
    d = paired_bootstrap_ci(good, bad, _brier, b=100)
    assert d is not None and d == (-1.0, -1.0)
    assert not (d[0] <= 0 <= d[1])


def test_split_rows_by_date_boundary():
    days = [date(2026, 1, d) for d in (5, 6, 7, 8, 8)]
    rows = [row(i, True, 0.6, "AA", day) for i, day in enumerate(days)]
    train, test = split_rows(rows, train_frac=0.6)
    assert [r.case.decided_on.day for r in train] == [5, 6, 7]
    assert [r.case.decided_on.day for r in test] == [8, 8]  # 경계 날짜는 전부 검증 쪽


def test_decide_accepts_threshold_injection():
    matches = [Match(case(i, True), 1.0, {}) for i in range(3)]
    assert decide(matches).label == "recommend"  # 기본: p≈0.71 ≥ 0.6
    assert decide(matches, Thresholds(recommend_p=0.9)).label == "caution"
    assert decide(matches, Thresholds(prior=50.0)).label == "caution"  # 강한 사전분포 → 50%로
    assert decide(matches, Thresholds(min_samples=4)).label == "insufficient"


def test_patterns_require_min_samples():
    q = Case(id=99, ticker="QQ", decided_on=date(2026, 6, 2), tags=frozenset({"dip_buy"}))
    two = [case(1, True), case(2, False)]
    assert patterns(q, two) == []  # 2건은 표본 미달 — "2건 중 0건" 문장 차단
    three = [*two, case(3, True)]
    assert any(p.key == "dip_buy" for p in patterns(q, three))
