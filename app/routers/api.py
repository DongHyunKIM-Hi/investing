"""읽기 전용 JSON API (/api/v1). 외부 도구·스크립트용 — 화면과 같은 순수 함수를 그대로 호출한다.

인증은 세션과 별개로 `Authorization: Bearer <API_TOKEN>` (.env, 비우면 API 전체가 401).
쓰기 엔드포인트는 두지 않는다: 상담 기록은 LLM 대화·판정 고정(verdict_detail)과 묶여 있어
화면 흐름 밖에서 결정을 만들면 "그때 떴던 판정" 증거 사슬이 깨진다 (ROADMAP '하지 않을 것').
"""

import hmac
from dataclasses import asdict
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.books import MINE
from app.config import settings
from app.db import get_db
from app.models import Decision
from app.services.engine.case import case_from_decision
from app.services.holdings import watches
from app.services.market.prices import PriceService
from app.services.report import build_report, sell_case_from_decision, skip_case_from_decision
from app.services.scorecard import build_scorecard, judged_from_decision


def require_token(authorization: Annotated[str, Header()] = "") -> None:
    """Bearer 토큰 검사. 토큰이 설정돼 있지 않으면 API는 꺼진 것."""
    expected = f"Bearer {settings.api_token}"
    if not settings.api_token or not hmac.compare_digest(authorization.encode(), expected.encode()):
        raise HTTPException(401, "Authorization: Bearer <API_TOKEN> 이 필요합니다")


router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_token)], tags=["read-only"])
DB = Annotated[Session, Depends(get_db)]
Book = Literal["mine", "screen"]  # 내 거래 | 봇 가상 거래 (app/books.py)


class FillOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    side: str
    trade_date: date
    price: float
    quantity: float
    fee: float


class DecisionSummary(BaseModel):
    """결정 목록 한 줄 — 화면의 매매 기록 행과 같은 정보."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    ticker: str
    side: str
    source: str
    decided_on: date
    reason_tags: list[str]
    emotion: str | None
    conviction: int | None
    target_price: float | None
    stop_price: float | None
    horizon_days: int | None
    verdict: str | None
    win_prob: float | None
    user_action: str
    action_note: str | None
    book: str


class DecisionDetail(DecisionSummary):
    """결정 상세 — 판정 근거(verdict_detail)는 판정 당시 값으로 고정된 스냅샷이다."""

    reason_text: str | None
    context: dict[str, Any] | None
    outcome: dict[str, Any] | None
    verdict_detail: dict[str, Any] | None
    similar_ids: list[int]
    fills: list[FillOut]


@router.get("/decisions", response_model=list[DecisionSummary])
def list_decisions(
    db: DB,
    ticker: str | None = None,
    side: str | None = Query(None, pattern="^(buy|sell)$"),
    verdict: str | None = None,
    action: str | None = Query(None, pattern="^(executed|skipped|pending)$"),
    book: Book | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    q = select(Decision).order_by(Decision.decided_on.desc(), Decision.id.desc())
    if ticker:
        q = q.where(Decision.ticker == ticker.strip().upper())
    if side:
        q = q.where(Decision.side == side)
    if verdict:
        q = q.where(Decision.verdict == verdict)
    if action:
        q = q.where(Decision.user_action == action)
    if book:
        q = q.where(Decision.book == book)
    return db.scalars(q.limit(limit).offset(offset)).all()


@router.get("/decisions/{decision_id}", response_model=DecisionDetail)
def get_decision(db: DB, decision_id: int):
    d = db.get(Decision, decision_id)
    if d is None:
        raise HTTPException(404, "없는 결정입니다")
    return d


@router.get("/scorecard")
def scorecard(db: DB, book: Book = MINE) -> dict[str, Any]:
    """상담 성적표 — /backtest 상단과 같은 숫자 (당시 판정 고정 채점)."""
    consults = db.scalars(
        select(Decision).where(Decision.source == "consult", Decision.book == book)
    ).all()
    judged = [judged_from_decision(d) for d in consults if d.verdict]
    return jsonable_encoder(
        {side: asdict(build_scorecard(judged, side)) for side in ("buy", "sell")}
    )


@router.get("/report")
def report(db: DB, book: Book = MINE) -> dict[str, Any]:
    """껄껄껄 리포트 — /report 화면과 같은 집계."""
    # /report 화면과 같은 재료 수집 (routers/report.py 참고)
    rows = db.scalars(
        select(Decision).where(Decision.outcome.is_not(None), Decision.book == book)
    ).all()
    decisions = [d for d in rows if d.outcome]
    skipped = [d for d in decisions if (d.outcome or {}).get("status") == "skipped"]
    traded = [d for d in decisions if (d.outcome or {}).get("status") != "skipped"]
    built = build_report(
        [case_from_decision(d) for d in traded if d.side == "buy"],
        [sell_case_from_decision(d) for d in traded if d.side == "sell"],
        [skip_case_from_decision(d) for d in skipped],
    )
    return jsonable_encoder(asdict(built))


@router.get("/positions")
def positions(db: DB, book: Book = MINE) -> list[dict[str, Any]]:
    """보유 종목 + 계획 점검 — /positions 화면과 같은 결과 (시세는 캐시만 사용)."""
    rows = watches(db, PriceService(db), date.today(), book)
    return jsonable_encoder([{**asdict(w), "urgency": w.urgency} for w in rows])
