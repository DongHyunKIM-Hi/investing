"""CSV 가져오기 — 멱등성·결정 묶기·수동 체결 대체·상담 연결. 테스트 전용 Postgres 필요."""

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Decision, Fill
from app.services.importer.csv_parser import ParsedFill
from app.services.importer.pipeline import import_fills


def pf(ticker: str, side: str, day: date, key: str, qty: int = 10, seq: int = 0) -> ParsedFill:
    return ParsedFill(
        ticker=ticker,
        side=side,
        trade_date=day,
        seq=seq,
        price=Decimal("100"),
        quantity=Decimal(qty),
        fee=Decimal("1"),
        dedup_key=key,
    )


def count(db: Session, model: type) -> int:
    return db.scalar(select(func.count()).select_from(model)) or 0


def test_reimport_is_idempotent(db_session: Session):
    parsed = [
        pf("ZZZT", "buy", date(2026, 3, 2), "k1"),
        pf("ZZZT", "buy", date(2026, 3, 2), "k2", seq=1),
        pf("ZZZT", "sell", date(2026, 3, 9), "k3"),
    ]
    first = import_fills(db_session, parsed)
    assert (first.new_fills, first.duplicates, first.new_decisions) == (3, 0, 2)
    assert count(db_session, Fill) == 3
    assert count(db_session, Decision) == 2  # 같은 날·방향 2건은 결정 1건으로

    again = import_fills(db_session, parsed)
    assert (again.new_fills, again.duplicates, again.new_decisions) == (0, 3, 0)
    assert count(db_session, Fill) == 3
    assert count(db_session, Decision) == 2


def test_manual_fill_replaced_by_csv(db_session: Session):
    """상담 뒤 직접 기록한 체결은 같은 날 CSV가 들어오면 CSV로 대체된다."""
    d = Decision(
        ticker="ZZZT",
        side="buy",
        source="consult",
        decided_on=date(2026, 3, 2),
        reason_tags=["dip_buy"],
        similar_ids=[],
        user_action="executed",
    )
    manual = Fill(
        decision=d,
        ticker="ZZZT",
        side="buy",
        trade_date=date(2026, 3, 2),
        price=Decimal("99"),
        quantity=Decimal(10),
        dedup_key="manual:abc",
    )
    db_session.add_all([d, manual])
    db_session.flush()

    summary = import_fills(db_session, [pf("ZZZT", "buy", date(2026, 3, 2), "csv1")])
    assert summary.replaced_manual == 1
    assert summary.new_decisions == 0
    db_session.flush()
    remaining = db_session.scalars(select(Fill).where(Fill.ticker == "ZZZT")).all()
    assert [f.dedup_key for f in remaining] == ["csv1"]
    assert remaining[0].decision_id == d.id  # 상담 결정에 그대로 연결


def test_csv_links_open_consult_within_window(db_session: Session):
    """상담일(한국)이 체결일(미국)보다 하루 뒤여도 연결된다. 보류한 상담은 연결하지 않는다."""
    consult = Decision(
        ticker="ZZZT",
        side="buy",
        source="consult",
        decided_on=date(2026, 3, 3),  # 체결일 + 1일
        reason_tags=[],
        similar_ids=[],
        user_action="pending",
    )
    skipped = Decision(
        ticker="QQQT",
        side="buy",
        source="consult",
        decided_on=date(2026, 3, 2),
        reason_tags=[],
        similar_ids=[],
        user_action="skipped",
    )
    db_session.add_all([consult, skipped])
    db_session.flush()

    s1 = import_fills(db_session, [pf("ZZZT", "buy", date(2026, 3, 2), "l1")])
    assert s1.linked_decisions == 1 and s1.new_decisions == 0
    assert consult.user_action == "executed"  # 체결이 붙었으니 실행으로
    assert consult.source == "consult"

    s2 = import_fills(db_session, [pf("QQQT", "buy", date(2026, 3, 2), "l2")])
    assert s2.linked_decisions == 0 and s2.new_decisions == 1  # 보류 상담은 건드리지 않는다
    assert skipped.user_action == "skipped" and not skipped.fills


def test_csv_attaches_to_same_day_decision(db_session: Session):
    """어제 가져온 CSV 결정에 오늘 추가분(같은 날 체결)이 합류한다."""
    import_fills(db_session, [pf("ZZZT", "buy", date(2026, 3, 2), "a1")])
    summary = import_fills(db_session, [pf("ZZZT", "buy", date(2026, 3, 2), "a2", seq=1)])
    assert summary.new_decisions == 0
    assert count(db_session, Decision) == 1
    d = db_session.scalars(select(Decision)).one()
    assert len(d.fills) == 2
