"""평가 스냅샷: 오늘 기준 성적표·백테스트 요약을 마크다운 표 행 하나로 출력 (읽기 전용).

운영 로그(docs/ops-log.md)에 주 1회 행을 붙여 커밋한다 — 커밋 시각이 사후 조작 불가능한
운영 증거가 된다. 시세는 캐시만 쓰므로 scripts/recompute.py 뒤에 돌려야 최신이다.

  uv run python scripts/eval_snapshot.py             # 행만 출력
  uv run python scripts/eval_snapshot.py --header    # 표 머리까지 출력

crontab 예 (월요일 아침, recompute 뒤):
  40 8 * * 1 cd /path/to/investing && uv run python scripts/eval_snapshot.py >> docs/ops-log.md
"""

import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import func, select  # noqa: E402

from app.db import SessionLocal  # noqa: E402
from app.models import Decision, Fill  # noqa: E402
from app.schema import ensure_schema  # noqa: E402
from app.services.engine.backtest import backtest, score  # noqa: E402
from app.services.engine.case import case_from_decision  # noqa: E402
from app.services.scorecard import Scorecard, build_scorecard, judged_from_decision  # noqa: E402

HEADER = (
    "| 날짜 | 결정(상담) | 체결 | 매수 적중 | 매수 따름 | 매수 Brier"
    " | 매수 BT Brier | 매수 BT spread | 매도 적중 | 매도 따름 |"
)
RULE = "|---|---|---|---|---|---|---|---|---|---|"
# 스크리너가 고른 종목의 상담 (2026-12-09부터, docs/ops-log.md) — 사람이 고른 상담과 나눠 적는다
SCREEN = "screen"


def _rate(hit: int, n: int) -> str:
    return f"{hit}/{n}" if n else "–"


def _num(x: float | None, nd: int = 3) -> str:
    return f"{x:.{nd}f}" if x is not None else "–"


def _card_cells(card: Scorecard) -> tuple[str, str, str]:
    return (
        _rate(card.hits, card.scored),
        _rate(card.followed, card.followable),
        f"{_num(card.brier)} (n={card.brier_n})" if card.brier is not None else "–",
    )


def main(args: list[str]) -> int:
    ensure_schema()  # 코드가 먼저 바뀐 날 cron이 돌아도 밀린 마이그레이션부터 적용
    with SessionLocal() as db:
        decisions = db.scalars(select(Decision)).all()
        fill_count = db.scalar(select(func.count()).select_from(Fill)) or 0
    consults = [d for d in decisions if d.source == "consult"]
    bots = sum(1 for d in consults if (d.context or {}).get("origin") == SCREEN)
    consult_cell = f"{len(consults)}" + (f"·봇 {bots}" if bots else "")
    judged = [judged_from_decision(d) for d in consults if d.verdict]
    buy_card = build_scorecard(judged, "buy")
    sell_card = build_scorecard(judged, "sell")
    bt = score(backtest([case_from_decision(d) for d in decisions if d.side == "buy"]))
    buy_hit, buy_follow, buy_brier = _card_cells(buy_card)
    sell_hit, sell_follow, _ = _card_cells(sell_card)
    row = (
        f"| {date.today().isoformat()} | {len(decisions)}({consult_cell}) | {fill_count}"
        f" | {buy_hit} | {buy_follow} | {buy_brier}"
        f" | {_num(bt.brier)} (n={bt.judged}) | {_num(bt.spread, 2)}"
        f" | {sell_hit} | {sell_follow} |"
    )
    if "--header" in args:
        print(HEADER)
        print(RULE)
    print(row)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
