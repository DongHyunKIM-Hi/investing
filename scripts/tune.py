"""유사도 가중치 후보를 백테스트로 비교한다 (알려진 한계: 가중치는 직관값).

각 매매 시점에 그 이전에 청산된 매매만 보고 판정했을 때, 가중치 설정별로
- 판정이 나온 비율(coverage), 보정 승률의 Brier(낮을수록 좋음)와 BSS,
- 추천 승률 - 비추천 승률(spread, 높을수록 판정이 갈라짐)
을 표로 보여 준다. Brier 절대값은 기저 승률에 끌려다니므로 "0.25 = 동전"식 해석은 틀리기 쉽다.
해석은 BSS로: 0이면 늘 기저 승률만 말한 것과 동급, 양수면 그보다 나음, 음수면 그만도 못함.
데이터가 적으면 차이가 우연일 수 있으니 표본 수를 같이 본다.

  uv run python scripts/tune.py           # 매수, 가중치 후보
  uv run python scripts/tune.py sell      # 매도
  uv run python scripts/tune.py buy grid  # 후보 대신 0.05 단위 격자 탐색 (느림)
  uv run python scripts/tune.py buy rules # 판정 규칙(임계값·K·사전분포·중앙값 규칙) 변형 비교
  uv run python scripts/tune.py buy calib # 기본 설정의 승률 캘리브레이션 표 (말한 승률 vs 실제)
  uv run python scripts/tune.py sell horizon  # 매도 승패 기준: 판 뒤 20거래일(현재) vs 계획 기간

고르면 similarity.py의 WEIGHTS·TOP_K·MIN_SIMILARITY, verdict.py의 RECOMMEND_P·AGAINST_P·
AGAINST_MEDIAN·PRIOR를 손으로 바꾼다 (자동 반영하지 않음).

기본값 전환 기준 (사전 등록 — docs/EVALUATION.md):
  현재 설정 대비 paired 티커 블록 부트스트랩 80% CI(ΔBrier)가 0을 제외하고 BSS도 개선일 때만
  기본값을 바꾼다. CI가 0을 포함하면 표에서 앞서 보여도 바꾸지 않는다 (winner's curse 방지).
  표의 '검증' 열은 워크포워드(시간순 앞 60% 제외, 뒤 40%만 채점) Brier — 전체 Brier만 좋고
  검증이 나쁘면 과적합 신호다.
"""

import itertools
import sys
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import selectinload

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db import SessionLocal  # noqa: E402
from app.models import Decision, Fill, LotMatch, PriceBar  # noqa: E402
from app.schema import ensure_schema  # noqa: E402
from app.services.engine.backtest import (  # noqa: E402
    backtest,
    bootstrap_ci,
    calibration,
    paired_bootstrap_ci,
    score,
    split_rows,
    summarize,
)
from app.services.engine.case import case_from_decision  # noqa: E402
from app.services.engine.similarity import (  # noqa: E402
    MIN_SIMILARITY,
    REGIME_SCALES,
    TOP_K,
    WEIGHTS,
    find_similar,
)
from app.services.engine.verdict import Thresholds, decide, median  # noqa: E402
from app.services.outcomes import value_at  # noqa: E402

KEYS = ["tags", "context", "emotion", "plan", "ticker", "conviction", "horizon"]
CANDIDATES: dict[str, dict[str, float]] = {
    "현재": dict(WEIGHTS),
    "확신·기간": {
        "tags": 0.35,
        "context": 0.30,
        "emotion": 0.10,
        "plan": 0.05,
        "ticker": 0.10,
        "conviction": 0.05,
        "horizon": 0.05,
    },
    "확신 강조": {"tags": 0.35, "context": 0.30, "emotion": 0.1, "ticker": 0.1, "conviction": 0.15},
    "기간 강조": {"tags": 0.35, "context": 0.30, "emotion": 0.1, "ticker": 0.1, "horizon": 0.15},
    "이유 중심": {"tags": 0.55, "context": 0.25, "emotion": 0.10, "plan": 0.05, "ticker": 0.05},
    "상황 중심": {"tags": 0.25, "context": 0.50, "emotion": 0.10, "plan": 0.05, "ticker": 0.10},
    "종목 무시": {"tags": 0.45, "context": 0.40, "emotion": 0.10, "plan": 0.05, "ticker": 0.00},
    "감정 강조": {"tags": 0.35, "context": 0.30, "emotion": 0.25, "plan": 0.05, "ticker": 0.05},
    "종목 강조": {"tags": 0.30, "context": 0.30, "emotion": 0.10, "plan": 0.05, "ticker": 0.25},
}


def grid() -> dict[str, dict[str, float]]:
    out = {}
    steps = [x / 20 for x in range(0, 21)]
    for tags, context, emotion, ticker in itertools.product(steps, steps, steps, steps):
        plan = round(1 - tags - context - emotion - ticker, 2)
        if plan < 0 or plan > 0.2 or tags + context < 0.5:
            continue
        w = {"tags": tags, "context": context, "emotion": emotion, "plan": plan, "ticker": ticker}
        out["/".join(f"{w.get(k, 0.0):.2f}" for k in KEYS)] = w
    return out


# 판정 규칙 변형: (이름, find_similar 인자, Thresholds 인자) — 모듈 상수는 건드리지 않는다
RULES: list[tuple[str, dict, dict]] = [
    ("현재", {}, {}),
    ("중앙값 규칙 없음", {}, {"against_median": -9.0}),
    ("0.55/0.45", {}, {"recommend_p": 0.55, "against_p": 0.45}),
    ("0.65/0.35", {}, {"recommend_p": 0.65, "against_p": 0.35}),
    ("사전분포 1", {}, {"prior": 1.0}),
    ("사전분포 4", {}, {"prior": 4.0}),
    ("K=5", {"k": 5}, {}),
    ("K=20", {"k": 20}, {}),
    ("유사도 0.25↑", {"min_similarity": 0.25}, {}),
    ("유사도 0.5↑", {"min_similarity": 0.5}, {}),
    ("시장 국면 포함", {"scales": REGIME_SCALES}, {}),  # 상황 지표에 SPY 200일선 대비 추가
]


def rules(history: list, side: str) -> None:
    """같은 가중치로 판정 규칙만 바꿔 보며 라벨별 실제 성적을 비교한다."""
    resolved = [c for c in history if c.win is not None]
    print(f"{'변형':<12} {'판정':>7} {'Brier':>6} {'spread':>7}  라벨: n/승률/중앙값")
    for name, sim_kw, consts in RULES:
        th = Thresholds(**consts)
        kw = {"k": TOP_K, "min_similarity": MIN_SIMILARITY, **sim_kw}
        rows = [(c, decide(find_similar(c, history, **kw), th)) for c in resolved]
        judged = [(c, v) for c, v in rows if v.label != "insufficient"]
        brier = (
            sum((v.win_prob - (1.0 if c.win else 0.0)) ** 2 for c, v in judged) / len(judged)
            if judged
            else None
        )
        cells, rate = [], {}
        for label in ("recommend", "caution", "against", "insufficient"):
            cs = [c for c, v in rows if v.label == label]
            wr = sum(1 for c in cs if c.win) / len(cs) if cs else None
            rate[label] = wr
            md = median(c.ret for c in cs)
            wr_s = f"{wr * 100:3.0f}%" if wr is not None else "  –"
            md_s = f"{md * 100:+5.1f}" if md is not None else "    –"
            cells.append(f"{label[:3]} {len(cs):>3}/{wr_s}/{md_s}")
        rec, agn = rate["recommend"], rate["against"]
        spread = f"{(rec - agn) * 100:+4.0f}%" if rec is not None and agn is not None else "    –"
        brier_s = f"{brier:.3f}" if brier is not None else "    –"
        head = f"{name:<12} {len(judged):>3}/{len(resolved):<3} {brier_s:>6} {spread:>7}"
        print(f"{head}  {'  '.join(cells)}")


def _adj_series(db, ticker: str) -> pd.Series:
    rows = db.execute(
        select(PriceBar.day, PriceBar.adj_close)
        .where(PriceBar.ticker == ticker)
        .order_by(PriceBar.day)
    ).all()
    return pd.Series([r[1] for r in rows], index=pd.Index([r[0] for r in rows]))


def _sell_plan_returns(db, sells: list[Decision]) -> dict[int, dict[str, float | None]]:
    """매도마다 세 기준의 '판 뒤 수익률'(양수면 판 뒤 올랐음 = 너무 일찍 판 것).

    cur: 판 뒤 20거래일 (outcome.post_exit_20d, 현재 기준)
    plan_end: 판 날 → 살 때 계획한 기간이 끝나는 날(매수 상담일 + horizon_days).
        계획 기간을 넘겨 팔았으면 없음
    fwd_h: 판 날 → horizon_days 뒤
    계획은 FIFO로 짝지어진 매수 중 수량이 가장 큰 lot의 매수 상담에서 가져온다.
    CSV 매수에는 계획이 없다.
    """
    buys = {d.id: d for d in db.scalars(select(Decision).where(Decision.side == "buy")).all()}
    fills = {f.id: f for f in db.scalars(select(Fill)).all()}
    by_sell_fill: dict[int, list[LotMatch]] = defaultdict(list)
    for m in db.scalars(select(LotMatch)).all():
        by_sell_fill[m.sell_fill_id].append(m)
    series: dict[str, pd.Series] = {}
    out: dict[int, dict[str, float | None]] = {}
    for d in sells:
        o = d.outcome or {}
        if o.get("post_exit_20d") is None or not d.fills:
            continue
        plans = []
        for f in d.fills:
            for m in by_sell_fill.get(f.id, []):
                bf = fills.get(m.buy_fill_id)
                bd = buys.get(bf.decision_id) if bf and bf.decision_id else None
                if bd and bd.horizon_days:
                    plans.append((float(m.quantity), bd.decided_on, bd.horizon_days))
        row: dict[str, float | None] = {"cur": o["post_exit_20d"], "plan_end": None, "fwd_h": None}
        if plans:
            _, bought_on, horizon = max(plans)
            s = series.setdefault(d.ticker, _adj_series(db, d.ticker))
            sold_on = date.fromisoformat(o["sold_on"])
            base = value_at(s, sold_on)
            last = s.index[-1] if len(s) else None
            for key, end in (
                ("plan_end", bought_on + timedelta(days=horizon)),
                ("fwd_h", sold_on + timedelta(days=horizon)),
            ):
                if base and last is not None and sold_on < end <= last:
                    row[key] = (value_at(s, end) or 0) / base - 1
                    row[f"{key}_on"] = end.toordinal()  # 이 기준으로 승패가 확정된 날
            row["horizon"] = float(horizon)
        out[d.id] = row
    return out


def horizon(db, sells: list[Decision]) -> None:
    """매도 승패 기준 비교. 기준을 바꿔도 Top-K 판정이 더 갈리지 않으면 20거래일을 유지한다."""
    rets = _sell_plan_returns(db, sells)
    with_plan = [r for r in rets.values() if "horizon" in r]
    print(
        f"판 뒤 20일 확정 {len(rets)}건, 그중 살 때 계획이 있는 매도 {len(with_plan)}건 "
        f"(계획 기간: {dict(Counter(int(r['horizon']) for r in with_plan))})"
    )
    crits = ("cur", "plan_end", "fwd_h")
    print(f"\n{'기준':<9} {'확정':>4}  잘 판 비율  중앙값(피한 손익)  20일 기준과 승패 일치")
    for c in crits:
        vals = [r[c] for r in rets.values() if r[c] is not None]
        if not vals:
            print(f"{c:<9}    0")
            continue
        good = sum(1 for v in vals if v <= 0) / len(vals)
        same = [r for r in rets.values() if r[c] is not None and (r["cur"] <= 0) == (r[c] <= 0)]
        md = median(-v for v in vals) or 0.0
        agree = len(same) / len(vals) * 100
        print(f"{c:<9} {len(vals):>4}  {good * 100:8.0f}%  {md * 100:+14.1f}%  {agree:18.0f}%")
    print("\n이유별 '잘 판' 비율 (n):  cur / plan_end / fwd_h")
    by_tag: dict[str, list[dict]] = defaultdict(list)
    for d in sells:
        if d.id in rets:
            tags = sorted(t for t in d.reason_tags or [] if t != "unknown")
            by_tag["+".join(tags) or "(없음)"].append(rets[d.id])
    for tag, rows in sorted(by_tag.items()):
        cells = []
        for c in crits:
            vals = [r[c] for r in rows if r[c] is not None]
            good = sum(1 for v in vals if v <= 0) / len(vals) * 100 if vals else None
            cells.append(f"{good:3.0f}% ({len(vals):>3})" if good is not None else "  –  (  0)")
        print(f"  {tag:<28} {'  '.join(cells)}")
    print("\n백테스트 (기준별로 승패를 바꿔 Top-K 판정):")
    print(f"  {'기준':<9} {'판정':>7} {'Brier':>6} {'spread':>7}  추천 n/승률  비추천 n/승률")
    for c in crits:
        hist = []
        for d in sells:
            base = case_from_decision(d)
            r = rets.get(d.id, {})
            v = r.get(c)
            if v is None:
                hist.append(replace(base, win=None, ret=None, closed_on=None))
                continue
            # 확정일도 그 기준의 날로: 판정 시점에 아직 모르던 결과를 쓰지 않도록
            on = date.fromordinal(int(r[f"{c}_on"])) if f"{c}_on" in r else base.closed_on
            hist.append(replace(base, win=v <= 0, ret=-v, closed_on=on))
        bt = backtest(hist)
        sc, by = score(bt), summarize(bt)
        brier = f"{sc.brier:.3f}" if sc.brier is not None else "–"
        spread = f"{sc.spread * 100:+.0f}%" if sc.spread is not None else "–"
        head = f"  {c:<9} {sc.judged:>3}/{sc.total:<3} {brier:>6} {spread:>7}"
        print(f"{head}  {_cell(by['recommend']):<12} {_cell(by['against'])}")


def _cell(s) -> str:
    return f"{s.n:>2}/{s.win_rate * 100:3.0f}%" if s.win_rate is not None else f"{s.n:>2}/  –"


def main(side: str, mode: str) -> None:
    ensure_schema()  # 코드가 먼저 바뀐 날 cron이 돌아도 밀린 마이그레이션부터 적용
    with SessionLocal() as db:
        decisions = db.scalars(
            select(Decision).where(Decision.side == side).options(selectinload(Decision.fills))
        ).all()
        if mode == "horizon":
            if side != "sell":
                print("horizon 비교는 매도만: uv run python scripts/tune.py sell horizon")
                return
            horizon(db, list(decisions))
            return
    history = [case_from_decision(d) for d in decisions]
    resolved = [c for c in history if c.win is not None]
    tagged = sum(1 for c in resolved if c.tags)
    print(f"{side}: 결정 {len(history)}건, 승패 확정 {len(resolved)}건 (이유 태깅 {tagged}건)")
    if len(resolved) < 10:
        print("표본이 10건 미만이라 비교가 의미 없어요. 더 쌓인 뒤 다시 돌리세요.")
    if mode == "rules":
        rules(history, side)
        return
    if mode == "calib":
        bt = backtest(history)
        sc = score(bt)
        bss = f"{sc.bss:+.2f}" if sc.bss is not None else "–"
        base = f"{sc.base_rate * 100:.0f}%" if sc.base_rate is not None else "–"
        brier = f"{sc.brier:.3f}" if sc.brier is not None else "–"
        print(f"기본 설정: 판정 {sc.judged}/{sc.total}건, Brier {brier}, BSS {bss} (기저 {base})")
        print(f"{'예측 구간':<10} {'건수':>4} {'말한 승률':>8} {'실제 승률':>8}")
        for b in calibration(bt):
            if not b.n:
                continue
            assert b.predicted is not None and b.actual is not None
            rng = f"{b.lo * 100:3.0f}–{b.hi * 100:3.0f}%"
            print(f"{rng:<10} {b.n:>4} {b.predicted * 100:>7.0f}% {b.actual * 100:>7.0f}%")
        return
    candidates = grid() if mode == "grid" else CANDIDATES
    rows = []
    for name, w in candidates.items():
        bt = backtest(history, w)
        wf = score(split_rows(bt)[1])  # 워크포워드: 시간순 뒤 40%만 채점
        rows.append((name, w, bt, score(bt), summarize(bt), wf))
    rows.sort(key=lambda r: (r[3].brier if r[3].brier is not None else 9, -r[3].coverage))
    keys = "/".join(KEYS)
    head = f"{'설정':<10} {'가중치 ' + keys:<34} {'판정':>6} {'Brier':>6} {'BSS':>6}"
    print(head + f" {'검증':>6} {'spread':>7}  추천 n/승률  비추천 n/승률")
    for name, w, _, sc, by, wf in rows[:25]:
        ws = "/".join(f"{w.get(k, 0.0):.2f}" for k in KEYS)
        brier = f"{sc.brier:.3f}" if sc.brier is not None else "–"
        bss = f"{sc.bss:+.2f}" if sc.bss is not None else "–"
        wfb = f"{wf.brier:.3f}" if wf.brier is not None else "–"
        spread = f"{sc.spread * 100:+.0f}%" if sc.spread is not None else "–"
        judged = f"{sc.judged}/{sc.total}"
        rec, agn = _cell(by["recommend"]), _cell(by["against"])
        print(
            f"{name:<10} {ws:<34} {judged:>6} {brier:>6} {bss:>6} {wfb:>6} {spread:>7}"
            f"  {rec:<12} {agn}"
        )
    _print_bootstrap(history, rows)


def _brier(rows) -> float | None:
    return score(rows).brier


def _print_bootstrap(history: list, rows: list) -> None:
    """현재 설정의 Brier 구간과, 변형별 ΔBrier paired 구간 (티커 블록 부트스트랩, 80%)."""
    base = backtest(history)
    ci = bootstrap_ci(base, _brier)
    if ci is None:
        print("\n부트스트랩 구간: 티커가 2개 미만이거나 판정이 없어 계산 불가")
        return
    print(f"\n현재 설정 Brier 80% CI [{ci[0]:.3f}, {ci[1]:.3f}] (티커 블록 부트스트랩 B=1000)")
    print("현재 대비 ΔBrier paired 80% CI (음수 = 개선, 0 포함 = 전환 금지):")
    for name, _, bt, _, _, _ in rows[:10]:
        if name == "현재":
            continue
        d = paired_bootstrap_ci(bt, base, _brier)
        if d is None:
            print(f"  {name:<12} 계산 불가")
            continue
        verdict = "0 포함 → 전환 금지" if d[0] <= 0 <= d[1] else "0 제외"
        print(f"  {name:<12} [{d[0]:+.3f}, {d[1]:+.3f}]  {verdict}")
    print("전환 기준(사전 등록): paired CI가 0을 제외하고 BSS도 개선일 때만 기본값 변경")


if __name__ == "__main__":
    args = sys.argv[1:]
    main(args[0] if args else "buy", args[1] if len(args) > 1 else "candidates")
