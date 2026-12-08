"""MCP 서버 구현 함수 — Claude Code 경로의 상담 루프. 테스트 전용 Postgres 필요."""

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.mcp_server import _action, _fill, _positions, _recompute, _record, _scorecard, _start
from app.models import Decision, JobRun
from app.services.beast import is_beast
from app.services.market.prices import PriceService
from tests.fakes import FakeProvider


def svc(db: Session) -> PriceService:
    return PriceService(db, provider=FakeProvider())


def test_start_returns_situation_vocab_and_guide(db_session: Session):
    text = _start(db_session, "zzzt", "buy", True, svc(db_session))
    d = db_session.scalars(select(Decision)).one()
    assert f"상담 #{d.id}" in text and "ZZZT" in text
    assert "야수의 심장" in text  # beast 지침
    assert "dip_buy" in text and "fomo" in text  # 어휘
    assert "권유" in text and "consult_record" in text  # 지침과 다음 단계
    assert is_beast(d.context)

    again = _start(db_session, "ZZZT", "buy", False, svc(db_session))  # 판정 전 상담은 이어간다
    assert f"상담 #{d.id}" in again
    assert db_session.scalars(select(Decision)).one().id == d.id


def test_record_judges_and_reports_verdict(db_session: Session):
    _start(db_session, "ZZZT", "buy", False, svc(db_session))
    d = db_session.scalars(select(Decision)).one()
    text = _record(db_session, d.id, ["dip_buy"], "calm", 3, "빠져서 삼", 120.0, 90.0, 10, None)
    assert d.verdict is not None
    assert "판정" in text and "자문이 아닙니다" in text and "consult_action" in text
    # 두 번째 기록 시도는 이미 판정됐다고 알려준다
    assert "이미 판정" in _record(
        db_session, d.id, ["dip_buy"], "calm", 3, "x", None, None, None, None
    )


def test_record_enforces_beast_plan(db_session: Session):
    _start(db_session, "ZZZT", "buy", True, svc(db_session))
    d = db_session.scalars(select(Decision)).one()
    with pytest.raises(ValueError, match="야수의 심장"):
        _record(db_session, d.id, ["dip_buy"], "calm", 3, "단타", None, None, None, None)


def test_action_and_fill_flow(db_session: Session):
    prices = svc(db_session)
    _start(db_session, "ZZZT", "buy", False, prices)
    d = db_session.scalars(select(Decision)).one()
    _record(db_session, d.id, ["dip_buy"], "calm", 3, "삼", None, None, 10, None)

    skipped = _action(db_session, d.id, "skipped", "판정 상관없이 참음", prices)
    assert "보류" in skipped and d.user_action == "skipped"
    assert (d.outcome or {}).get("status") == "skipped"  # '샀다면' 추적 시작

    done = _action(db_session, d.id, "executed", "", prices)
    assert "record_fill" in done and d.outcome is None  # 샀다면 추적은 리셋

    filled = _fill(db_session, d.id, "2026-03-02", "100", "10", "0", prices)
    assert "체결 기록" in filled and len(d.fills) == 1
    assert (d.outcome or {}).get("status") in ("open", "partial", "closed")


def test_summaries_and_recompute(db_session: Session):
    prices = svc(db_session)
    _start(db_session, "ZZZT", "buy", False, prices)
    d = db_session.scalars(select(Decision)).one()
    _record(db_session, d.id, ["dip_buy"], "calm", 3, "삼", None, None, None, None)
    _action(db_session, d.id, "executed", "", prices)
    _fill(db_session, d.id, "2026-03-02", "100", "10", "0", prices)

    assert "ZZZT" in _positions(db_session, prices)
    assert "매수" in _scorecard(db_session)
    out = _recompute(db_session, prices)
    assert "재계산 완료" in out
    assert db_session.scalars(select(JobRun).where(JobRun.name == "recompute")).first()
    assert _positions(db_session, PriceService(db_session, FakeProvider()))  # 캐시만으로 렌더


def test_start_rejects_bad_input(db_session: Session):
    with pytest.raises(ValueError, match="티커"):
        _start(db_session, "not a ticker!!", "buy", False, svc(db_session))
    with pytest.raises(ValueError, match="side"):
        _start(db_session, "ZZZT", "hold", False, svc(db_session))
