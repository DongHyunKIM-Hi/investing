from datetime import date
from typing import Any

from fastapi.templating import Jinja2Templates
from jinja2 import Undefined
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.books import BOOKS, SCREEN
from app.models import Decision
from app.paths import PKG_DIR
from app.services.review import override_text
from app.taxonomy import BUY_REASONS, EMOTIONS, SELL_REASONS, reasons_for


def _missing(value: object) -> bool:
    # outcome JSON에 키가 없으면 템플릿에서는 Undefined로 들어온다
    return value is None or isinstance(value, Undefined)


def pct(value: float | None, digits: int = 1) -> str:
    return "–" if _missing(value) or value is None else f"{value * 100:+.{digits}f}%"


def tone(value: float | None) -> str:
    if _missing(value) or value is None:
        return "muted"
    return "up" if value > 0 else "down" if value < 0 else "muted"


def book_tabs(db: Session, book: str) -> dict[str, Any]:
    """장부 전환 탭(_books.html)에 넘길 값. 봇 거래가 없는 사용자에게는 탭을 안 보여 준다."""
    has_screen = db.scalar(select(Decision.id).where(Decision.book == SCREEN).limit(1)) is not None
    return {"book": book, "show_books": has_screen or book == SCREEN}


templates = Jinja2Templates(directory=PKG_DIR / "templates")
templates.env.filters["pct"] = pct
templates.env.filters["tone"] = tone
templates.env.globals.update(
    BUY_REASONS=BUY_REASONS,
    SELL_REASONS=SELL_REASONS,
    EMOTIONS=EMOTIONS,
    reasons_for=reasons_for,
    override_text=override_text,
    today=date.today,
    BOOKS=BOOKS,
)
