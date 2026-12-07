"""대화 상담 루프(chat) — 가짜 LLM 각본 큐로 4경로 검증. 테스트 전용 Postgres 필요."""

from datetime import date
from typing import Any

import pytest
from sqlalchemy.orm import Session

from app.models import Decision
from app.services.consult import ConsultError, chat
from app.services.llm.consult import RecordInput, Turn
from tests.fakes import FakeConsultLLM

CTX = {"last_close": 100.0, "as_of": "2026-03-01", "ret_5d": 0.02}


def consult_decision(db: Session, ctx: dict[str, Any] | None = None) -> Decision:
    d = Decision(
        ticker="ZZZT",
        side="buy",
        source="consult",
        decided_on=date(2026, 3, 2),
        reason_tags=[],
        similar_ids=[],
        user_action="pending",
        context=ctx or dict(CTX),
    )
    db.add(d)
    db.flush()
    return d


def record(**kw: Any) -> RecordInput:
    base: dict[str, Any] = {
        "reason_tags": ["dip_buy"],
        "emotion": "calm",
        "conviction": 3,
        "reason_summary": "빠져서 삼",
    }
    return RecordInput.model_validate({**base, **kw})


def text_turn(text: str) -> Turn:
    return Turn(content=[{"type": "text", "text": text}], text=text)


def record_turn(rec: RecordInput | None, error: str | None = None, tid: str = "t1") -> Turn:
    content = [{"type": "tool_use", "id": tid, "name": "record_decision", "input": {}}]
    return Turn(content=content, text="", record=rec, tool_use_id=tid, error=error)


def test_question_turn_returns_false(db_session: Session):
    d = consult_decision(db_session)
    llm = FakeConsultLLM([text_turn("왜 사려고 하세요?")])
    assert chat(db_session, d, llm, "ZZZT 사고 싶어요") is False
    assert d.verdict is None
    assert [m.role for m in d.messages] == ["user", "assistant"]


def test_record_turn_applies_and_judges(db_session: Session):
    d = consult_decision(db_session)
    llm = FakeConsultLLM([record_turn(record(stop_price=90.0, target_price=120.0))])
    assert chat(db_session, d, llm, "빠져서 사려고요") is True
    assert d.verdict is not None  # 과거 전적이 없으니 insufficient라도 판정은 남는다
    assert d.reason_tags == ["dip_buy"]
    assert float(d.stop_price or 0) == 90.0
    # 마지막 메시지는 성공 tool_result
    last = d.messages[-1]
    assert last.role == "user" and last.content[0]["type"] == "tool_result"
    assert not last.content[0]["is_error"]


def test_invalid_tool_input_retries_then_form_fallback(db_session: Session):
    d = consult_decision(db_session)
    llm = FakeConsultLLM(
        [record_turn(None, error="emotion 값이 이상해요"), record_turn(None, error="또 이상해요")]
    )
    with pytest.raises(ConsultError):
        chat(db_session, d, llm, "사고 싶어요")
    assert d.verdict is None
    errors = [
        m
        for m in d.messages
        if m.role == "user" and m.content and m.content[0].get("type") == "tool_result"
    ]
    assert len(errors) == 2 and all(m.content[0]["is_error"] for m in errors)


def test_beast_mode_rejects_record_without_plan_then_accepts(db_session: Session):
    d = consult_decision(db_session, ctx={**CTX, "mode": "beast"})
    llm = FakeConsultLLM(
        [
            record_turn(record()),  # 계획 없음 → 거부
            record_turn(record(target_price=110.0, stop_price=95.0, horizon_days=2)),
        ]
    )
    assert chat(db_session, d, llm, "단타로 먹고 나올게요") is True
    assert d.verdict is not None and d.horizon_days == 2
    # 시스템 프롬프트에 모드 안내가 들어갔고, 첫 기록은 오류 tool_result로 반려됐다
    assert "야수의 심장" in llm.situations[0]
    rejections = [
        m
        for m in d.messages
        if m.role == "user"
        and m.content
        and m.content[0].get("type") == "tool_result"
        and m.content[0].get("is_error")
    ]
    assert len(rejections) == 1
    assert "야수의 심장" in rejections[0].content[0]["content"]
