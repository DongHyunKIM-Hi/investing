"""BSS·기저 승률·캘리브레이션 — score()와 calibration()의 수학."""

from datetime import date

from app.services.engine.backtest import BacktestRow, calibration, score
from app.services.engine.case import Case
from app.services.engine.verdict import Verdict, stats


def row(win: bool, p: float, label: str = "recommend") -> BacktestRow:
    case = Case(
        id=0,
        ticker="T",
        decided_on=date(2026, 1, 5),
        win=win,
        closed_on=date(2026, 1, 2),
        ret=0.1 if win else -0.1,
    )
    verdict = Verdict(
        label=label,
        n=5,
        n_eff=3.0,
        win_prob=p,
        ci_low=max(p - 0.1, 0.0),
        ci_high=min(p + 0.1, 1.0),
        raw=stats([]),
        avg_return=None,
        avg_excess=None,
        avg_max_dd=None,
        early_exit_rate=None,
    )
    return BacktestRow(case, verdict)


def test_score_bss_against_base_rate():
    rows = [row(True, 0.9), row(True, 0.9), row(False, 0.1), row(False, 0.1)]
    rows.append(row(True, 0.5, label="insufficient"))  # 판정 없는 건은 계산에서 제외
    sc = score(rows)
    assert sc.judged == 4 and sc.total == 5
    assert sc.base_rate == 0.5
    assert sc.brier is not None and abs(sc.brier - 0.01) < 1e-9
    # 기준(늘 50%만 말함)의 Brier = 0.25 → BSS = 1 - 0.01/0.25 = 0.96
    assert sc.bss is not None and abs(sc.bss - 0.96) < 1e-9


def test_score_bss_undefined_on_degenerate_base_rate():
    sc = score([row(True, 0.8), row(True, 0.7)])  # 전승 → 기준 Brier 0
    assert sc.base_rate == 1.0
    assert sc.bss is None


def test_calibration_bins_and_edges():
    rows = [
        row(False, 0.05),
        row(False, 0.10),
        row(True, 0.55),
        row(False, 0.65),
        row(True, 1.0),  # 경계값은 마지막 구간에 들어간다
        row(True, 0.5, label="insufficient"),  # 제외
    ]
    bins = calibration(rows)
    assert [b.n for b in bins] == [2, 0, 1, 1, 1]
    low = bins[0]
    assert low.predicted is not None and abs(low.predicted - 0.075) < 1e-9
    assert low.actual == 0.0
    assert bins[1].predicted is None and bins[1].actual is None
    assert bins[2].actual == 1.0  # p=0.55 → 실제 승
    assert bins[4].n == 1 and bins[4].actual == 1.0
