"""이유가 비어 있는 결정 찾기. 홈 태깅 카드·매매 기록 머리·주간 회고가 같이 쓴다.

진행 중인 상담(판정 전)은 아직 이유를 적는 중이므로 '미태깅'으로 세지 않는다.
"""

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from app.books import MINE
from app.models import Decision


def untagged_filter() -> ColumnElement[bool]:
    return (
        Decision.tagged_at.is_(None)
        & (Decision.book == MINE)
        & or_(Decision.source != "consult", Decision.verdict.is_not(None))
    )


def count_untagged(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(Decision).where(untagged_filter())) or 0


def next_untagged(db: Session) -> Decision | None:
    """이유가 비어 있는 결정 중 가장 최근 것 하나 (홈·저장 뒤 이어서 태깅할 카드)."""
    return db.scalars(
        select(Decision)
        .where(untagged_filter())
        .order_by(Decision.decided_on.desc(), Decision.id.desc())
        .limit(1)
    ).first()
