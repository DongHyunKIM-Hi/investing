"""Claude Code용 MCP 서버 — 로컬 배포판의 대화 상담 경로 (docs/adr/0001).

대화는 사용자의 Claude(Code)가 진행하고, 이 서버는 상황 스냅샷·구조화 기록·판정·결과 조회를
도구로 제공한다. LLM 비용은 사용자의 Claude 구독이 부담하고, 데이터는 로컬 DB에 남는다.
상담 '대화 원본'은 Claude Code 쪽에 남고 DB에는 구조화 기록(이유·감정·계획)만 저장된다 —
append-only 대화 저장이 있는 웹 상담과 다른 점 (성적표·판정에 필요한 건 구조화 기록뿐).

등록: 이 리포 안에서는 .mcp.json으로 자동 인식. 밖에서는
  claude mcp add ggeol -- uv --directory /path/to/investing run python -m app.mcp_server
"""

import re
from collections.abc import Callable
from datetime import date
from typing import Any

from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.books import BOOKS, MINE, SCREEN
from app.db import SessionLocal
from app.models import Decision, Fill
from app.schema import ensure_schema
from app.services.beast import is_beast
from app.services.beast import plan_error as beast_plan_error
from app.services.consult import (
    apply_record,
    judge,
    needs_resume,
    open_consult,
    resume_consult,
    snapshot_context,
    start_consult,
)
from app.services.engine.verdict import VERDICTS
from app.services.holdings import watches
from app.services.jobs import RECOMPUTE, record_run
from app.services.llm.consult import Record, RecordInput, SellRecordInput, situation_text
from app.services.manual import parse_manual_fill
from app.services.manual import record_fill as save_fill
from app.services.market.prices import PriceService
from app.services.recompute import recompute_tickers, track_skipped
from app.services.scorecard import build_scorecard, judged_from_decision
from app.taxonomy import EMOTIONS, reasons_for

mcp = MCPServer(
    "ggeol",
    instructions=(
        "껄무새 탈출: 매매 전 '왜'를 기록하고 본인 과거 전적의 승률로 판정받는 도구. "
        "사용자가 미국 주식을 사거나 팔 뜻을 보이면 먼저 consult_start로 상담을 시작할 것. "
        "판정은 시스템이 한다 — 종목 추천·전망·승률 추측을 직접 하지 말 것."
    ),
)
TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
URGENT = 2  # positions 출력에서 강조할 알림 수준 (scripts/recompute.py와 동일)

GUIDE = """상담 진행 지침 (당신은 상담가 — 판정은 시스템이 한다):
- {first_q} 답이 모호하면 무엇을 보고 그랬는지 한 번만 더 묻기
- 아직 안 나온 것만 한 묶음씩 묻기 (질문은 모두 합쳐 4번 이내): {plan_items}
- 매수/매도 권유·종목 전망·가격 예측 금지.
  "살까요/팔까요?"에는 "본인의 과거 기록이 답해 줄 거예요" 한 문장만
- 아래 상황 지표와 사용자의 말이 어긋나면 숫자를 들어 한 번만 짚기 (훈계 금지)
- "10% 빠지면 손절"처럼 비율로 말하면 직전 종가 기준 달러 가격으로 환산해 되짚고 그 값을 기록
- 손절가를 안 정하겠다면 '손절 계획 없음'이라고 한 문장 알리고 그대로 두기 (설득 금지)
- 감정·확신도(1~5)는 대화에서 드러나면 추정, 안 드러나면 마지막에 한 번만 묻기
- 이유와 계획이 모두 모이면 그 턴에 바로 consult_record 도구 호출 (첫 답에 다 있으면 즉시)"""

BEAST_GUIDE = "- ⚠️ 야수의 심장 모드: 목표가·손절가·기간(1~2거래일)을 전부 숫자로 받아야만 기록 가능"


def _pct(v: float | None) -> str:
    return "-" if v is None else f"{v * 100:+.1f}%"


def _vocab(side: str) -> str:
    reasons = ", ".join(f"{k}={v}" for k, v in reasons_for(side).items())
    emotions = ", ".join(f"{k}={v}" for k, v in EMOTIONS.items())
    return f"이유 태그 코드(해당하는 것 모두, 추측 금지): {reasons}\n감정 코드: {emotions}"


def _get_consult(db: Session, decision_id: int) -> Decision:
    d = db.get(Decision, decision_id)
    if d is None or d.source != "consult":
        raise ValueError(f"상담 결정 {decision_id}번이 없습니다")
    return d


def _start(db: Session, ticker: str, side: str, beast: bool, prices: PriceService) -> str:
    symbol = ticker.strip().upper()
    if side not in ("buy", "sell"):
        raise ValueError("side는 buy 또는 sell")
    if not TICKER.match(symbol):
        raise ValueError(f"티커 형식이 아닙니다: {ticker}")
    today = date.today()
    d = open_consult(db, symbol, side)
    resumed = None
    if d is not None and needs_resume(d, today):
        resumed = resume_consult(d, snapshot_context(db, symbol, side, prices, today), today)
    if d is None:
        d = start_consult(db, symbol, prices, side, beast=beast)
    guide = GUIDE.format(
        first_q="왜 사려고 하는지 듣기." if side == "buy" else "왜 팔려고 하는지 듣기.",
        plan_items="목표가·손절가·예상 보유 기간(일)"
        if side == "buy"
        else "평균 매수가(모를 때만)",
    )
    if is_beast(d.context):
        guide += "\n" + BEAST_GUIDE
    lines = [
        f"상담 #{d.id} — {symbol} {'매수' if side == 'buy' else '매도'}"
        + (" · 🦁 야수의 심장(1~2일 단타)" if is_beast(d.context) else ""),
        f"(며칠 전 시작한 상담을 오늘 기준으로 이어갑니다 — 처음 시작 {resumed})"
        if resumed
        else "",
        "",
        situation_text(symbol, d.context or {}, side),
        "",
        _vocab(side),
        "",
        guide,
        "",
        f"기록 도구: consult_record(decision_id={d.id}, ...) → 판정이 돌아옵니다. "
        "이 도구가 판정 결과를 주기 전까지 승률·추천 여부를 임의로 말하지 마세요.",
    ]
    return "\n".join(line for line in lines if line is not None)


def _record(
    db: Session,
    decision_id: int,
    reason_tags: list[str],
    emotion: str,
    conviction: int,
    reason_summary: str,
    target_price: float | None,
    stop_price: float | None,
    horizon_days: int | None,
    avg_cost: float | None,
) -> str:
    d = _get_consult(db, decision_id)
    if d.verdict is not None:
        return (
            f"상담 #{d.id}은 이미 판정됐습니다: {VERDICTS[d.verdict]}. "
            "consult_action으로 실행/보류를 기록하세요."
        )
    base: dict[str, Any] = {
        "reason_tags": reason_tags,
        "emotion": emotion,
        "conviction": conviction,
        "reason_summary": reason_summary,
    }
    try:
        record: Record
        if d.side == "sell":
            record = SellRecordInput.model_validate({**base, "avg_cost": avg_cost})
        else:
            record = RecordInput.model_validate(
                {
                    **base,
                    "target_price": target_price,
                    "stop_price": stop_price,
                    "horizon_days": horizon_days,
                }
            )
    except ValidationError as e:
        raise ValueError(f"입력값을 확인하세요: {e.errors()[0]['msg']}") from None
    if d.side == "buy" and is_beast(d.context):
        if issue := beast_plan_error(target_price, stop_price, horizon_days):
            raise ValueError(issue)
    apply_record(d, record)
    judge(db, d)
    return _verdict_text(db, d)


def _verdict_text(db: Session, d: Decision) -> str:
    detail = d.verdict_detail or {}
    v = detail.get("verdict") or {}
    lines = [
        f"⚖️ 판정 #{d.id} {d.ticker}: {VERDICTS.get(d.verdict or '', d.verdict)}",
        f"한 줄 결론: {detail.get('headline', '-')}",
    ]
    if v.get("n"):
        lines.append(
            f"비슷한 과거 {'매수' if d.side == 'buy' else '매도'} {v['n']}건 기준 보정 승률 "
            f"{_pct(d.win_prob)} (비교 가능한 청산 완료 전적 {detail.get('history_size', '?')}건)"
        )
    for f in detail.get("flags", []):
        lines.append(f"  [{f.get('level')}] {f.get('text')}")
    ids = [m["id"] for m in detail.get("matches", [])][:3]
    if ids:
        by_id = {x.id: x for x in db.scalars(select(Decision).where(Decision.id.in_(ids)))}
        sims = {m["id"]: m["similarity"] for m in detail.get("matches", [])}
        lines.append("가장 비슷했던 과거 결정:")
        for i in ids:
            if o := by_id.get(i):
                lines.append(f"  - #{i} {o.ticker} {o.decided_on} (유사도 {sims[i]:.2f})")
    lines += [
        "",
        "표본이 작을수록 우연일 수 있고, 이 판정은 투자 자문이 아닙니다 (본인 과거 기록의 통계).",
        f"다음: 실행하면 consult_action({d.id}, 'executed'),"
        f" 참으면 consult_action({d.id}, 'skipped')."
        " 판정과 다르게 행동하면 note에 이유 한 줄을 남기세요.",
    ]
    return "\n".join(lines)


def _action(db: Session, decision_id: int, action: str, note: str, prices: PriceService) -> str:
    if action not in ("executed", "skipped", "pending"):
        raise ValueError("action은 executed | skipped | pending")
    d = _get_consult(db, decision_id)
    d.action_note = note.strip()[:300] or None
    if not d.fills:  # 실제 체결이 붙은 뒤에는 '샀음'이 사실이라 바꾸지 않는다
        d.user_action = action
        if action == "skipped":
            track_skipped(db, prices, ids=[d.id])
        elif (d.outcome or {}).get("status") == "skipped":
            d.outcome = None
    if action == "executed":
        return (
            f"#{d.id} 실행으로 기록. 체결가가 확정되면(장 마감 후) "
            f"record_fill({d.id}, 체결일, 가격, 수량)으로 체결을 남기세요 — "
            "그래야 결과가 추적됩니다."
        )
    if action == "skipped":
        return f"#{d.id} 보류로 기록. '그날 샀다면'의 결과를 매일 재계산 때 자동 추적합니다."
    return f"#{d.id} 미정으로 기록."


def _fill(
    db: Session,
    decision_id: int,
    trade_date: str,
    price: str,
    quantity: str,
    fee: str,
    prices: PriceService,
) -> str:
    d = _get_consult(db, decision_id)
    mf = parse_manual_fill(trade_date, price, quantity, fee, date.today())
    warnings = save_fill(db, d, mf, prices)
    text = (
        f"#{d.id} {d.ticker} {d.side} 체결 기록: "
        f"{mf.quantity}주 @ ${mf.price} ({mf.trade_date}) — 결과 재계산 완료."
    )
    if warnings:
        text += "\n경고: " + " / ".join(warnings)
    return text + "\n나중에 증권사 CSV를 올리면 같은 날 체결은 CSV 원본으로 자동 대체됩니다."


def _positions(db: Session, prices: PriceService) -> str:
    today = date.today()
    rows = watches(db, prices, today)
    bots = len(watches(db, prices, today, SCREEN))
    tail = [f"(봇 가상 보유 {bots}종목은 따로 — /positions?book=screen)"] if bots else []
    if not rows:
        return "\n".join(["보유 종목이 없습니다.", *tail])
    out = ["보유 현황 (시세는 캐시 기준 — 갱신은 recompute_all):"]
    for w in rows:
        ret = _pct(w.position_return)
        last = f"${w.last_close:.2f} ({w.as_of})" if w.last_close else "시세 없음"
        out.append(
            f"- {w.ticker} {w.quantity:g}주 @ ${w.avg_cost:.2f} · 현재 {last}"
            f" · {ret} · 보유 {w.held_days}일"
        )
        for a in w.alerts:
            out.append(f"    [{a.level}] {a.text}")
    return "\n".join([*out, *tail])


def _scorecard(db: Session) -> str:
    consults = db.scalars(select(Decision).where(Decision.source == "consult")).all()
    out = ["상담 성적표 (당시 판정 고정 채점):"]
    for book, name in BOOKS.items():
        judged = [judged_from_decision(d) for d in consults if d.verdict and d.book == book]
        if not judged and book != MINE:
            continue
        out.append(f"[{name}]")
        for side, label in (("buy", "매수"), ("sell", "매도")):
            c = build_scorecard(judged, side)
            hit = f"{c.hits}/{c.scored}" if c.scored else "-"
            follow = f"{c.followed}/{c.followable}" if c.followable else "-"
            bss = f"{c.bss:+.2f}" if c.bss is not None else "-"
            out.append(f"- {label}: 판정 {c.n}건 · 적중 {hit} · 판정 따름 {follow} · BSS {bss}")
    return "\n".join(out)


def _recompute(db: Session, prices: PriceService) -> str:
    tickers = list(db.scalars(select(Fill.ticker).distinct()))
    warnings = recompute_tickers(db, tickers, prices)
    warnings += track_skipped(db, prices)
    record_run(db, RECOMPUTE, warnings)
    urgent = [w for w in watches(db, prices, date.today()) if w.urgency <= URGENT]
    out = [f"재계산 완료: 종목 {len(tickers)}개, 경고 {len(warnings)}건"]
    out += [f"  경고: {w}" for w in warnings]
    for w in urgent:
        out += [f"  점검: {w.ticker} — " + " / ".join(a.text for a in w.alerts)]
    return "\n".join(out)


def _run(fn: Callable[..., str], *args: Any) -> str:
    """도구 호출 1건 = 세션 1개. 성공 시 커밋, 오류는 사용자에게 보여줄 문장으로."""
    with SessionLocal() as db:
        try:
            result = fn(db, *args)
            db.commit()
            return result
        except ValueError as e:
            db.rollback()
            return f"오류: {e}"


@mcp.tool()
def consult_start(ticker: str, side: str = "buy", beast: bool = False) -> str:
    """매매 상담 시작 (사고팔기 전에 먼저). 지금 상황 스냅샷·이유/감정 어휘·상담 지침을 돌려준다.

    beast=True는 야수의 심장(하이리스크 1~2거래일 단타, 매수 전용) — 계획 없이는 판정하지 않는다.
    같은 종목·방향의 판정 전 상담이 있으면 새로 만들지 않고 오늘 기준으로 이어간다.
    """
    with SessionLocal() as db:
        try:
            result = _start(db, ticker, side, beast, PriceService(db))
            db.commit()
            return result
        except ValueError as e:
            db.rollback()
            return f"오류: {e}"


@mcp.tool()
def consult_record(
    decision_id: int,
    reason_tags: list[str],
    emotion: str,
    conviction: int,
    reason_summary: str,
    target_price: float | None = None,
    stop_price: float | None = None,
    horizon_days: int | None = None,
    avg_cost: float | None = None,
) -> str:
    """상담에서 들은 이유·감정·확신도(1~5)·계획을 기록하고 판정을 받는다.

    reason_tags·emotion은 consult_start가 준 코드만. reason_summary는 사용자가 말한 이유 한두 문장.
    매수는 target_price/stop_price/horizon_days(안 정했으면 생략), 매도는 avg_cost(모르면 생략).
    돌아온 판정(추천/신중/비추천/데이터 부족)과 근거를 그대로 전달할 것 — 지어내지 말 것.
    """
    return _run(
        _record, decision_id, reason_tags, emotion, conviction, reason_summary,
        target_price, stop_price, horizon_days, avg_cost,
    )  # fmt: skip


@mcp.tool()
def consult_action(decision_id: int, action: str, note: str = "") -> str:
    """판정 뒤 사용자의 선택을 기록한다: executed(실행) | skipped(보류) | pending(미정).

    보류한 건은 '그날 샀다면'의 결과가 자동 추적돼 참은 게 잘한 건지도 채점된다.
    판정과 다르게 행동할 때는 note에 이유 한 줄 (성적표의 '판정 거스른' 패턴에 쓰임).
    """
    with SessionLocal() as db:
        try:
            result = _action(db, decision_id, action, note, PriceService(db))
            db.commit()
            return result
        except ValueError as e:
            db.rollback()
            return f"오류: {e}"


@mcp.tool()
def record_fill(
    decision_id: int, trade_date: str, price: str, quantity: str, fee: str = "0"
) -> str:
    """실행한 상담에 실제 체결을 기록한다 (trade_date는 YYYY-MM-DD, 가격·수량은 숫자 문자열).

    체결가는 확정된 값만(미래 날짜 불가). 기록 즉시 그 종목의 FIFO·결과 지표를 재계산한다.
    """
    with SessionLocal() as db:
        try:
            result = _fill(db, decision_id, trade_date, price, quantity, fee, PriceService(db))
            db.commit()
            return result
        except ValueError as e:
            db.rollback()
            return f"오류: {e}"


@mcp.tool()
def positions() -> str:
    """보유 종목과 계획 점검 알림 (손절 이탈·목표 도달·기간 초과). 시세는 캐시 기준."""
    with SessionLocal() as db:
        return _positions(db, PriceService(db))


@mcp.tool()
def scorecard() -> str:
    """상담 성적표: 판정 적중률·판정 따른 비율·BSS (당시 판정 고정 채점)."""
    with SessionLocal() as db:
        return _scorecard(db)


@mcp.tool()
def recompute_all() -> str:
    """시세를 받아 전 종목 결과·보류 추적을 갱신하고 점검 알림을 돌려준다 (매일 1회면 충분)."""
    with SessionLocal() as db:
        try:
            result = _recompute(db, PriceService(db))
            db.commit()
            return result
        except ValueError as e:
            db.rollback()
            return f"오류: {e}"


def main() -> None:
    ensure_schema()  # 웹을 한 번도 안 띄운 설치본도 첫 도구 호출에 테이블이 있게
    mcp.run()


if __name__ == "__main__":
    main()
