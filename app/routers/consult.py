import logging
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.books import MINE, as_book
from app.config import settings
from app.db import get_db
from app.models import Decision, Fill
from app.services.beast import BEAST, MAX_HORIZON_DAYS, is_beast, plan_error
from app.services.chart_data import decision_chart
from app.services.consult import (
    apply_record,
    chat,
    held_tickers,
    judge,
    needs_resume,
    open_consult,
    resume_consult,
    snapshot_context,
    start_consult,
    visible_messages,
)
from app.services.engine.backtest import backtest, calibration, score, summarize
from app.services.engine.case import case_from_decision
from app.services.engine.verdict import EARLY_EXIT, VERDICTS
from app.services.llm.consult import ConsultError, Record, RecordInput, SellRecordInput, get_llm
from app.services.llm.keywords import suggest_tags
from app.services.market.prices import PriceService
from app.services.recompute import track_skipped
from app.services.scorecard import ACTIONS, build_scorecard, judged_from_decision
from app.services.tagging import count_untagged, impact_of, next_untagged, tag_coverage
from app.services.weekly import weekly_review
from app.web import book_tabs, templates

log = logging.getLogger(__name__)
router = APIRouter()
DB = Annotated[Session, Depends(get_db)]
TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
USER_ACTIONS = {"executed", "skipped", "pending"}
NOTE_MAX = 300  # 판정을 거스른 이유 한 줄
TAG_NUDGE_MIN = 5  # 이유 없는 결정이 이만큼 쌓이면 홈에서 바로 태깅 카드를 보여준다
SIDES = {"buy", "sell"}


def _llm():
    return get_llm(settings.anthropic_api_key, settings.consult_model, settings.consult_effort)


def _get(db: Session, decision_id: int) -> Decision:
    d = db.get(Decision, decision_id)
    if d is None or d.source != "consult":
        raise HTTPException(404)
    return d


def _resume(db: Session, d: Decision) -> tuple[date | None, str | None]:
    """전에 시작한 상담을 오늘 이어간다: 결정일·지표를 오늘 기준으로. (원래 시작일, 시세 오류).

    보기만 하는 GET에서는 부르지 않는다. 상담 시작 버튼·대화·폼 제출·'이어가기' 버튼처럼
    계속하겠다는 동작에서만 부른다.
    """
    today = date.today()
    if not needs_resume(d, today):
        return None, None
    try:
        ctx = snapshot_context(db, d.ticker, d.side, PriceService(db), today, d.book)
    except Exception as e:  # 시세 공급자 오류는 종류가 다양하다. 전에 본 상황으로 계속한다
        log.warning("consult %s resume: 시세를 못 받아 전 스냅샷 유지 (%s)", d.id, e)
        db.rollback()
        return None, f"시세를 받지 못했어요 ({e}). 전에 본 상황 그대로 이어갑니다."
    started = resume_consult(d, ctx, today)
    db.commit()
    return started, None


def _talk(request: Request, db: Session, d: Decision, **extra: Any) -> HTMLResponse:
    """판정 전 상담 화면."""
    suggested, emotion = suggest_tags(d.reason_text or "", d.side)
    ctx = {
        "d": d,
        "messages": visible_messages(d),
        "llm_enabled": _llm() is not None,
        "suggested": suggested,
        "suggested_emotion": emotion,
        "stale": needs_resume(d, date.today()),  # 전에 시작한 상담: '오늘 기준으로 이어가기' 안내
        "resumed_from": None,
        "error": None,
        **extra,
    }
    return templates.TemplateResponse(request, "consult/talk.html", ctx)


def _form_error(
    request: Request,
    db: Session,
    d: Decision,
    reasons: list[str] | None,
    reason_text: str,
    emotion: str,
    resumed: date | None,
    resume_error: str | None,
    message: str,
) -> HTMLResponse:
    """폼 입력이 거부됐을 때: 입력한 태그·감정을 유지한 채 상담 화면을 422로 다시 그린다."""
    suggested, emo = suggest_tags(reason_text, d.side)
    if resume_error:
        message = f"{resume_error} {message}"
    response = _talk(
        request,
        db,
        d,
        suggested=[*(reasons or []), *suggested],
        suggested_emotion=emotion if emotion != "unknown" else emo,
        resumed_from=resumed.isoformat() if resumed else None,
        error=message,
    )
    response.status_code = 422
    return response


def _num(raw: str) -> float | None:
    cleaned = raw.replace(",", "").replace("$", "").strip()
    if not cleaned:
        return None
    try:
        return float(Decimal(cleaned))
    except InvalidOperation:
        return None


@router.get("/consult", response_class=HTMLResponse)
def consult_home(
    request: Request, db: DB, ticker: str = "", side: str = "buy", error: str | None = None
):
    recent = db.scalars(
        select(Decision)
        .where(Decision.source == "consult", Decision.book == MINE)
        .order_by(Decision.id.desc())
        .limit(20)
    ).all()
    fill_count = db.scalar(select(func.count()).select_from(Fill)) or 0
    untagged = count_untagged(db)
    tag_next = next_untagged(db) if untagged >= TAG_NUDGE_MIN else None
    return templates.TemplateResponse(
        request,
        "consult/home.html",
        {
            "recent": recent,
            "fill_count": fill_count,
            "untagged": untagged,
            "tag_next": tag_next,  # 실현 손익이 큰 매매부터 (손익이 아직 없으면 최근 것)
            "tag_by_pnl": tag_next is not None and impact_of(tag_next.outcome) > 0,
            "tag_cov": tag_coverage(db) if tag_next else None,
            "tag_queue": True,
            "llm_enabled": _llm() is not None,
            "ticker": ticker,
            "side": side if side in SIDES else "buy",
            "held": held_tickers(db),
            "review": weekly_review(db, PriceService(db), date.today()),
            "error": error,
            "VERDICTS": VERDICTS,
            "beast_max_days": MAX_HORIZON_DAYS,
        },
    )


@router.post("/consult")
def consult_start(
    request: Request,
    db: DB,
    ticker: Annotated[str, Form()],
    side: Annotated[str, Form()] = "buy",
    mode: Annotated[str, Form()] = "",
):
    symbol = ticker.strip().upper()
    if side not in SIDES:
        raise HTTPException(400)
    if not TICKER.match(symbol):
        return consult_home(request, db, ticker, side, error="티커 형식이 아닙니다 (예: IONQ)")
    if existing := open_consult(db, symbol, side):
        _resume(db, existing)  # 며칠 전 상담이면 오늘 기준으로 옮긴 뒤 이어간다 (모드도 그대로)
        return RedirectResponse(f"/consult/{existing.id}", status_code=303)
    try:
        d = start_consult(db, symbol, PriceService(db), side, beast=mode == BEAST)
    except ValueError as e:
        db.rollback()
        return consult_home(request, db, ticker, side, error=str(e))
    db.commit()
    return RedirectResponse(f"/consult/{d.id}", status_code=303)


@router.get("/consult/{decision_id}", response_class=HTMLResponse)
def consult_page(
    request: Request,
    db: DB,
    decision_id: int,
    error: str | None = None,
    notice: str | None = None,
):
    d = _get(db, decision_id)
    if d.verdict is None:
        return _talk(request, db, d, error=error, resumed_from=notice)
    detail = d.verdict_detail or {}
    ids = [m["id"] for m in detail.get("matches", [])]
    by_id = {x.id: x for x in db.scalars(select(Decision).where(Decision.id.in_(ids)))}
    matches = [(m, by_id[m["id"]]) for m in detail.get("matches", []) if m["id"] in by_id]
    fills = sorted(d.fills, key=lambda f: (f.trade_date, f.seq, f.id))
    return templates.TemplateResponse(
        request,
        "consult/verdict.html" if d.side == "buy" else "consult/sell_verdict.html",
        {
            "d": d,
            "detail": detail,
            "matches": matches,
            "fills": fills,
            "chart": decision_chart(db, d, PriceService(db), date.today()),
            "error": error,
            "notice": notice,
            "VERDICTS": VERDICTS,
        },
    )


@router.post("/consult/{decision_id}/resume")
def consult_resume(db: DB, decision_id: int):
    """며칠 전에 시작한 상담을 오늘 기준으로 이어간다 (상담 화면·정리 화면의 '이어가기')."""
    d = _get(db, decision_id)
    if d.verdict is not None:
        return RedirectResponse(f"/consult/{d.id}", status_code=303)
    started, error = _resume(db, d)
    params = {"notice": started.isoformat()} if started else {"error": error} if error else {}
    query = f"?{urlencode(params)}" if params else ""
    return RedirectResponse(f"/consult/{d.id}{query}", status_code=303)


@router.post("/consult/{decision_id}/delete")
def consult_delete(db: DB, decision_id: int, next: Annotated[str, Form()] = ""):
    """잘못 시작했거나 그만둔 상담을 지운다. 실제 체결이 붙은 결정은 매매 기록이므로 못 지운다."""
    d = _get(db, decision_id)
    if d.fills:
        raise HTTPException(400, "체결이 연결된 상담은 지울 수 없어요.")
    db.delete(d)
    db.commit()
    back = next if next.startswith("/trades/") else "/consult"
    return RedirectResponse(back, status_code=303)


@router.post("/consult/{decision_id}/chat", response_class=HTMLResponse)
def consult_chat(request: Request, db: DB, decision_id: int, message: Annotated[str, Form()]):
    d = _get(db, decision_id)
    llm = _llm()
    text = message.strip()
    if llm is None or d.verdict is not None or not text:
        raise HTTPException(400)
    _resume(db, d)
    try:
        done = chat(db, d, llm, text)
    except ConsultError as e:
        db.rollback()
        db.refresh(d)
        return templates.TemplateResponse(
            request,
            "consult/_messages.html",
            {"d": d, "messages": visible_messages(d), "error": str(e)},
        )
    db.commit()
    if done:
        return Response(headers={"HX-Redirect": f"/consult/{d.id}"})
    return templates.TemplateResponse(
        request, "consult/_messages.html", {"d": d, "messages": visible_messages(d), "error": None}
    )


@router.post("/consult/{decision_id}/suggest", response_class=HTMLResponse)
def consult_suggest(
    request: Request,
    db: DB,
    decision_id: int,
    reason_text: Annotated[str, Form()] = "",
    reasons: Annotated[list[str] | None, Form()] = None,
    emotion: Annotated[str, Form()] = "unknown",
):
    """이유를 적고 나면 키워드로 태그를 미리 골라 준다 (API 키 없이 동작). 이미 고른 건 유지."""
    d = _get(db, decision_id)
    suggested, suggested_emotion = suggest_tags(reason_text, d.side)
    return templates.TemplateResponse(
        request,
        "consult/_chips.html",
        {
            "d": d,
            "suggested": [*(reasons or []), *suggested],
            "suggested_emotion": emotion if emotion != "unknown" else suggested_emotion,
        },
    )


@router.post("/consult/beast")
def beast_quick(
    request: Request,
    db: DB,
    ticker: Annotated[str, Form()],
    target_price: Annotated[str, Form()] = "",
    stop_price: Annotated[str, Form()] = "",
    horizon_days: Annotated[str, Form()] = "1",
    reason_text: Annotated[str, Form()] = "",
):
    """오늘의 단타 한 번에 기록: 상담 시작 → 계획 기록 → 판정까지 한 화면에서.

    하루에 같은 종목을 여러 번 사고팔아도 기록은 그날 첫 매수 전에 한 번이면 된다 — 가져온 그날
    매수 체결이 모두 이 결정에 붙는다 (importer/pipeline). 이유는 적은 글에서 태그를 추정한다.
    """
    symbol = ticker.strip().upper()
    if not TICKER.match(symbol):
        return consult_home(request, db, ticker, error="티커 형식이 아닙니다 (예: SOXL)")
    try:
        record = RecordInput.model_validate(
            {
                "reason_tags": ["unknown"],
                "emotion": "unknown",
                "conviction": 3,
                "target_price": _num(target_price),
                "stop_price": _num(stop_price),
                "horizon_days": int(horizon_days) if horizon_days.strip().isdigit() else None,
                "reason_summary": reason_text,
            }
        )
    except ValidationError as e:
        return consult_home(
            request, db, symbol, error=f"입력값을 확인하세요: {e.errors()[0]['msg']}"
        )
    if issue := plan_error(record.target_price, record.stop_price, record.horizon_days):
        return consult_home(request, db, symbol, error=issue)
    tags, emotion = suggest_tags(reason_text)
    record = record.model_copy(
        update={"reason_tags": tags or ["unknown"], "emotion": emotion or "unknown"}
    )
    d = open_consult(db, symbol, "buy")
    if d is not None and not is_beast(d.context):
        return consult_home(
            request,
            db,
            symbol,
            error=f"{symbol} 일반 상담이 진행 중이에요. 아래 목록에서 먼저 끝내 주세요.",
        )
    try:
        if d is None:
            d = start_consult(db, symbol, PriceService(db), "buy", beast=True)
        else:
            _resume(db, d)
    except ValueError as e:
        db.rollback()
        return consult_home(request, db, symbol, error=str(e))
    apply_record(d, record, reason_text)
    judge(db, d)
    db.commit()
    return RedirectResponse(f"/consult/{d.id}", status_code=303)


@router.post("/consult/{decision_id}/form", response_class=HTMLResponse)
def consult_form(
    request: Request,
    db: DB,
    decision_id: int,
    reason_text: Annotated[str, Form()] = "",
    reasons: Annotated[list[str] | None, Form()] = None,
    emotion: Annotated[str, Form()] = "unknown",
    conviction: Annotated[int, Form()] = 3,
    target_price: Annotated[str, Form()] = "",
    stop_price: Annotated[str, Form()] = "",
    horizon_days: Annotated[str, Form()] = "",
    avg_cost: Annotated[str, Form()] = "",
):
    d = _get(db, decision_id)
    if d.verdict is not None:
        return RedirectResponse(f"/consult/{d.id}", status_code=303)
    resumed, resume_error = _resume(db, d)
    base = {
        "reason_tags": reasons or ["unknown"],
        "emotion": emotion,
        "conviction": conviction,
        "reason_summary": reason_text,
    }
    try:
        record: Record
        if d.side == "sell":
            record = SellRecordInput.model_validate({**base, "avg_cost": _num(avg_cost)})
        else:
            record = RecordInput.model_validate(
                {
                    **base,
                    "target_price": _num(target_price),
                    "stop_price": _num(stop_price),
                    "horizon_days": int(horizon_days) if horizon_days.strip().isdigit() else None,
                }
            )
    except ValidationError as e:
        return _form_error(
            request, db, d, reasons, reason_text, emotion, resumed, resume_error,
            f"입력값을 확인하세요: {e.errors()[0]['msg']}",
        )  # fmt: skip
    # 야수의 심장 모드: 계획(목표가·손절가·1~2일)이 완성되지 않으면 판정하지 않는다
    if isinstance(record, RecordInput) and is_beast(d.context):
        if issue := plan_error(record.target_price, record.stop_price, record.horizon_days):
            return _form_error(
                request, db, d, reasons, reason_text, emotion, resumed, resume_error, issue
            )
    apply_record(d, record, reason_text)
    judge(db, d)
    db.commit()
    return RedirectResponse(f"/consult/{d.id}", status_code=303)


@router.post("/consult/{decision_id}/rejudge")
def consult_rejudge(db: DB, decision_id: int):
    d = _get(db, decision_id)
    if d.tagged_at is None:
        raise HTTPException(400)
    judge(db, d)
    db.commit()
    return RedirectResponse(f"/consult/{d.id}", status_code=303)


@router.post("/consult/{decision_id}/action")
def consult_action(
    db: DB,
    decision_id: int,
    action: Annotated[str, Form()],
    note: Annotated[str, Form()] = "",
    next: Annotated[str, Form()] = "",
):
    d = _get(db, decision_id)
    if action not in USER_ACTIONS:
        raise HTTPException(400)
    d.action_note = note.strip()[:NOTE_MAX] or None
    if not d.fills:  # CSV로 실제 체결이 연결된 뒤에는 '샀음'이 사실이므로 바꾸지 않는다
        d.user_action = action
        if action == "skipped":
            # 시세 조회가 실패해도 선택은 저장한다 (다음 재계산 때 다시 시도)
            track_skipped(db, PriceService(db), ids=[d.id])
        elif (d.outcome or {}).get("status") == "skipped":
            d.outcome = None
    db.commit()
    # '샀어요/팔았어요'를 고르면 체결을 바로 적을 수 있게 그 칸으로 내려간다
    if next.startswith("/trades/"):  # 정리 화면에서 왔으면 그리로
        return RedirectResponse(next, status_code=303)
    anchor = "#fills" if action == "executed" and not d.fills else ""
    return RedirectResponse(f"/consult/{d.id}{anchor}", status_code=303)


@router.get("/backtest", response_class=HTMLResponse)
def backtest_page(request: Request, db: DB, book: str = MINE):
    book = as_book(book)
    decisions = db.scalars(select(Decision).where(Decision.book == book)).all()
    buy_cases = [case_from_decision(d) for d in decisions if d.side == "buy"]
    sell_cases = [case_from_decision(d) for d in decisions if d.side == "sell"]
    rows = backtest(buy_cases)
    sell_rows = backtest(sell_cases)
    # 상담 성적표: 당시 화면에 떴던 판정(verdict, 그때 데이터로 고정) vs 실제 결과
    consults = [d for d in decisions if d.source == "consult"]
    judged = [judged_from_decision(d) for d in consults if d.verdict]
    unfinished = sorted(
        (d for d in consults if d.verdict is None), key=lambda d: (d.decided_on, d.id), reverse=True
    )
    return templates.TemplateResponse(
        request,
        "consult/backtest.html",
        {
            **book_tabs(db, book),
            "rows": rows,
            "summary": summarize(rows),
            "sell_summary": summarize(sell_rows),
            "buy_score": score(rows),
            "sell_score": score(sell_rows),
            # 승패 미확정이라 채점에서 빠진 수 — 생존 편향을 숨기지 않고 병기한다
            "buy_excluded": len(buy_cases) - len(rows),
            "sell_excluded": len(sell_cases) - len(sell_rows),
            "calib": calibration(rows),
            "cards": [build_scorecard(judged, side) for side in ("buy", "sell")],
            "unfinished": unfinished,
            "VERDICTS": VERDICTS,
            "ACTIONS": ACTIONS,
            "EARLY_EXIT": EARLY_EXIT,
        },
    )
