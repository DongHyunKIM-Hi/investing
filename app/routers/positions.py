"""보유 현황·계획 점검: 지금 들고 있는 종목을 살 때 남긴 계획과 대조한다."""

from datetime import UTC, date, datetime
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.books import MINE, as_book
from app.db import get_db
from app.services.holdings import watches
from app.services.jobs import RECOMPUTE, is_stale, last_run, record_run
from app.services.market.prices import PriceService
from app.services.recompute import recompute_tickers
from app.web import book_tabs, templates

router = APIRouter()
DB = Annotated[Session, Depends(get_db)]


@router.get("/positions", response_class=HTMLResponse)
def positions_page(request: Request, db: DB, notice: str | None = None, book: str = MINE):
    today = date.today()
    book = as_book(book)
    held = watches(db, PriceService(db), today, book)
    cost = sum(w.avg_cost * w.quantity for w in held)
    value = sum((w.last_close or w.avg_cost) * w.quantity for w in held)
    stale = [w.ticker for w in held if w.as_of is None or (today - w.as_of).days > 4]
    last = last_run(db, RECOMPUTE)
    return templates.TemplateResponse(
        request,
        "positions.html",
        {
            **book_tabs(db, book),
            "watches": held,
            "cost": cost,
            "value": value,
            "total_return": value / cost - 1 if cost else None,
            "alerts": sum(1 for w in held if w.urgency <= 2),
            "stale": stale,
            "notice": notice,
            "today": today,
            "last_run": last,
            "last_run_stale": is_stale(last, datetime.now(UTC)),
        },
    )


@router.post("/positions/refresh")
def positions_refresh(db: DB, book: Annotated[str, Form()] = MINE):
    """보유 종목 시세를 오늘까지 받고 결과도 다시 계산한다."""
    book = as_book(book)
    held = [w.ticker for w in watches(db, PriceService(db), date.today(), book)]
    warnings = recompute_tickers(db, held, PriceService(db))
    record_run(db, RECOMPUTE, warnings)
    db.commit()
    notice = " / ".join(warnings) if warnings else f"{len(held)}개 종목 시세를 갱신했어요."
    params = {"notice": notice} | ({"book": book} if book != MINE else {})
    return RedirectResponse(f"/positions?{urlencode(params)}", status_code=303)
