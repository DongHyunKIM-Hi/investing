from datetime import date
from typing import Any

from fastapi.templating import Jinja2Templates
from jinja2 import Undefined
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.books import BOOKS, MINE
from app.models import Decision
from app.paths import PKG_DIR
from app.services.review import override_text
from app.taxonomy import BUY_REASONS, EMOTIONS, SELL_REASONS, reasons_for


def _missing(value: object) -> bool:
    # outcome JSON에 키가 없으면 템플릿에서는 Undefined로 들어온다
    return value is None or isinstance(value, Undefined)


def pct(value: float | None, digits: int = 1) -> str:
    return "–" if _missing(value) or value is None else f"{value * 100:+.{digits}f}%"


def usd(value: float | None, digits: int = 0) -> str:
    """손익 금액(달러): +$1,234 / -$1,234. 반올림해서 0이면 부호 없이 $0."""
    if _missing(value) or value is None:
        return "–"
    amount = round(value, digits)
    sign = "+" if amount > 0 else "-" if amount < 0 else ""
    return f"{sign}${abs(amount):,.{digits}f}"


def tone(value: float | None) -> str:
    if _missing(value) or value is None:
        return "muted"
    return "up" if value > 0 else "down" if value < 0 else "muted"


def book_tabs(db: Session, book: str) -> dict[str, Any]:
    """장부 전환 탭(_books.html)에 넘길 값. 기록이 있는 장부만, 내 거래뿐이면 탭을 안 보여 준다."""
    used = set(db.scalars(select(Decision.book).distinct())) | {MINE, book}
    return {"book": book, "show_books": len(used) > 1, "books_used": used}


templates = Jinja2Templates(directory=PKG_DIR / "templates")
templates.env.filters["pct"] = pct
templates.env.filters["tone"] = tone
templates.env.filters["usd"] = usd
templates.env.globals.update(
    BUY_REASONS=BUY_REASONS,
    SELL_REASONS=SELL_REASONS,
    EMOTIONS=EMOTIONS,
    reasons_for=reasons_for,
    override_text=override_text,
    today=date.today,
    BOOKS=BOOKS,
)
