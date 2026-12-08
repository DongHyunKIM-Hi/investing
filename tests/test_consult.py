from datetime import date

from app.services.engine.checks import Plan, check_plan
from app.services.llm.consult import (
    RECORD_TOOL,
    SYSTEM_PROMPT,
    RecordInput,
    situation_text,
    to_turn,
    tool_result,
)
from app.services.llm.keywords import suggest_tags
from app.taxonomy import BUY_REASONS

TODAY = date(2026, 10, 19)
CTX = {"last_close": 30.0, "ret_5d": 0.22, "ret_20d": 0.5, "rsi14": 78, "as_of": "2026-10-16"}


def plan(**kw) -> Plan:
    base = dict(
        tags=frozenset({"theme"}),
        emotion=None,
        conviction=3,
        target_price=40.0,
        stop_price=27.0,
        horizon_days=30,
    )
    return Plan(**{**base, **kw})


def texts(flags) -> str:
    return " | ".join(f.text for f in flags)


def test_no_stop_is_high_flag_first():
    flags = check_plan(plan(stop_price=None), {"last_close": 30.0}, TODAY)
    assert flags[0].level == "high" and "손절가 없이" in flags[0].text


def test_chase_warning_unless_admitted():
    assert "추격 매수" in texts(check_plan(plan(), CTX, TODAY))
    admitted = check_plan(plan(tags=frozenset({"momentum_chase"})), CTX, TODAY)
    assert "추격 매수" not in texts(admitted)
    assert "과열" in texts(admitted)


def test_price_sanity_and_reward_risk():
    assert "현재가(30.00) 이상" in texts(check_plan(plan(stop_price=31.0), CTX, TODAY))
    assert "손익비" in texts(check_plan(plan(target_price=32.0, stop_price=27.0), CTX, TODAY))
    assert "손익비" not in texts(check_plan(plan(target_price=40.0, stop_price=27.0), CTX, TODAY))


def test_emotion_and_earnings_flags():
    ctx = {**CTX, "next_earnings": "2026-11-05"}
    flags = texts(check_plan(plan(emotion="fomo"), ctx, TODAY))  # 보유 30일 안에 실적
    assert "조급한" in flags and "실적발표가 17일" in flags
    assert "실적" not in texts(check_plan(plan(horizon_days=7), ctx, TODAY))


def test_mirror_test_flags_price_only_reasons():
    # 실적·뉴스·장기 확신 없이 가격·분위기 이유뿐이면 짚는다
    assert "뭘로 돈 버는지" in texts(
        check_plan(plan(tags=frozenset({"technical", "momentum_chase"})), CTX, TODAY)
    )
    assert "뭘로 돈 버는지" not in texts(
        check_plan(plan(tags=frozenset({"earnings", "theme"})), CTX, TODAY)
    )
    # 태그가 없거나, '남의 추천만' 플래그가 이미 뜨는 경우는 겹쳐 짚지 않는다
    assert "뭘로 돈 버는지" not in texts(check_plan(plan(tags=frozenset()), CTX, TODAY))
    tip_only = check_plan(plan(tags=frozenset({"community_tip"})), CTX, TODAY)
    assert "남의 추천" in texts(tip_only) and "뭘로 돈 버는지" not in texts(tip_only)


def test_apply_record_keeps_invalidation_in_context():
    from app.models import Decision
    from app.services.consult import apply_record

    base = dict(reason_tags=["theme"], emotion="fomo", conviction=3, reason_summary="테마")
    d = Decision(ticker="IONQ", side="buy", source="consult", decided_on=TODAY)
    d.context = {"last_close": 30.0}
    apply_record(d, RecordInput.model_validate({**base, "invalidation": " 성장률 꺾이면 "}))
    assert d.context == {"last_close": 30.0, "invalidation": "성장률 꺾이면"}

    d2 = Decision(ticker="IONQ", side="buy", source="consult", decided_on=TODAY)
    apply_record(d2, RecordInput.model_validate({**base, "invalidation": "  "}))
    assert (d2.context or {}).get("invalidation") is None


def test_keyword_suggestion():
    text = "양자컴퓨터 뉴스 보고 며칠째 급등하길래 지금 아니면 놓칠 것 같아서"
    tags, emotion = suggest_tags(text)
    assert {"theme", "news", "momentum_chase"} <= set(tags)
    assert emotion == "fomo"
    assert suggest_tags("") == ([], None)
    assert "dip_buy" in suggest_tags("고점 대비 반토막 나서 싸 보여서")[0]


def test_to_turn_text_only():
    turn = to_turn([{"type": "thinking", "thinking": ""}, {"type": "text", "text": "왜 사세요?"}])
    assert turn.text == "왜 사세요?" and turn.record is None and turn.tool_use_id is None


def test_to_turn_record():
    content = [
        {"type": "text", "text": "기록할게요."},
        {
            "type": "tool_use",
            "id": "toolu_1",
            "name": "record_decision",
            "input": {
                "reason_tags": ["theme", "momentum_chase"],
                "emotion": "fomo",
                "conviction": 4,
                "target_price": 45,
                "stop_price": None,
                "horizon_days": 30,
                "reason_summary": "양자 테마 급등",
            },
        },
    ]
    turn = to_turn(content)
    assert isinstance(turn.record, RecordInput) and turn.tool_use_id == "toolu_1"
    assert turn.record.stop_price is None and turn.record.conviction == 4


def test_to_turn_invalid_record_reports_error():
    bad = {"type": "tool_use", "id": "t", "name": "record_decision", "input": {"conviction": 9}}
    turn = to_turn([bad])
    assert turn.record is None and turn.error and turn.tool_use_id == "t"
    assert tool_result("t", turn.error, True)[0]["is_error"] is True


def test_to_turn_parallel_tool_use_answers_every_block():
    """한 턴에 tool_use가 2개 와도 전부 tool_result를 받아야 다음 호출이 400이 안 난다."""
    good_input = {
        "reason_tags": ["theme"],
        "emotion": "fomo",
        "conviction": 4,
        "target_price": 45,
        "stop_price": None,
        "horizon_days": 30,
        "reason_summary": "양자 테마 급등",
    }
    turn = to_turn(
        [
            {"type": "tool_use", "id": "t1", "name": "record_decision", "input": good_input},
            {"type": "tool_use", "id": "t2", "name": "record_decision", "input": good_input},
        ]
    )
    assert turn.record is not None and turn.tool_use_id == "t1"
    assert turn.extra_tool_ids == ("t2",)
    results = tool_result("t1", "기록했습니다", extra_ids=turn.extra_tool_ids)
    assert [(r["tool_use_id"], r["is_error"]) for r in results] == [("t1", False), ("t2", True)]


def test_to_turn_unknown_tool_is_errored_not_dropped():
    turn = to_turn([{"type": "tool_use", "id": "t9", "name": "other_tool", "input": {}}])
    assert turn.record is None and turn.tool_use_id == "t9" and turn.error


def test_prompt_and_tool_use_taxonomy_keys():
    schema = RECORD_TOOL["input_schema"]["properties"]
    assert schema["reason_tags"]["items"]["enum"] == list(BUY_REASONS)
    # strict 스키마라 nullable 필드도 required에 있어야 모델이 빼먹지 않는다
    assert "invalidation" in RECORD_TOOL["input_schema"]["required"]
    assert "momentum_chase: 급등 추격" in SYSTEM_PROMPT and "{" not in SYSTEM_PROMPT
    text = situation_text("IONQ", CTX)
    assert "$30.00" in text and "+22.0%" in text


def test_resume_moves_decision_to_today_and_keeps_first_start_date():
    from datetime import date as _date

    from app.models import Decision
    from app.services.consult import needs_resume, resume_consult

    d = Decision(ticker="IONQ", side="buy", source="consult", decided_on=_date(2026, 10, 27))
    d.context = {"last_close": 30.0, "as_of": "2026-10-26"}
    assert not needs_resume(d, _date(2026, 10, 27))
    assert needs_resume(d, _date(2026, 10, 29))

    started = resume_consult(d, {"last_close": 33.0, "as_of": "2026-10-28"}, _date(2026, 10, 29))
    assert started == _date(2026, 10, 27)
    assert d.decided_on == _date(2026, 10, 29)
    assert d.context == {"last_close": 33.0, "as_of": "2026-10-28", "started_on": "2026-10-27"}

    # 또 다른 날 이어가도 처음 시작일은 그대로
    started = resume_consult(d, {"last_close": 31.0}, _date(2026, 11, 2))
    ctx = d.context or {}
    assert started == _date(2026, 10, 27)
    assert ctx["started_on"] == "2026-10-27"
    assert "이 상담은 2026-10-27에 시작해" in situation_text("IONQ", ctx)
    assert "시작해" not in situation_text("IONQ", CTX)
