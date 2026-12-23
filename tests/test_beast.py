"""야수의 심장 모드: 계획 필수 규칙과 '단타는 단타끼리' 분리."""

from datetime import date

from app.models import Decision
from app.services.beast import (
    BEAST,
    MODE_KEY,
    is_beast,
    is_short_hold,
    overstay_days,
    plan_error,
    same_mode,
)
from app.services.consult import resume_consult
from app.services.engine.case import Case
from app.services.llm.consult import situation_text


def case(id: int, beast: bool = False, **kw) -> Case:
    ctx = {"ret_5d": 0.1, MODE_KEY: BEAST} if beast else {"ret_5d": 0.1}
    return Case(id=id, ticker="TSLA", decided_on=date(2026, 6, 1), context=ctx, **kw)


def test_is_beast():
    assert is_beast({MODE_KEY: BEAST})
    assert not is_beast({MODE_KEY: "other"})
    assert not is_beast({})
    assert not is_beast(None)


def test_plan_error_requires_all_three():
    assert plan_error(None, None, None) == (
        "야수의 심장 모드는 목표가·손절가·기간(일) 없이는 판정하지 않아요. 숫자로 적어 주세요."
    )
    missing_stop = plan_error(110.0, None, 2)
    assert missing_stop is not None and "손절가" in missing_stop
    assert missing_stop is not None and "목표가" not in missing_stop


def test_plan_error_horizon_and_price_sanity():
    assert plan_error(110.0, 95.0, 1) is None
    assert plan_error(110.0, 95.0, 2) is None
    too_long = plan_error(110.0, 95.0, 3)
    assert too_long is not None and "1~2거래일" in too_long
    inverted = plan_error(95.0, 110.0, 2)
    assert inverted is not None and "손절가가 목표가보다" in inverted


def test_same_mode_separates_day_trades():
    beasts = [case(1, beast=True), case(2, beast=True)]
    normals = [case(3), case(4), case(5)]
    assert same_mode(case(9, beast=True), beasts + normals) == beasts
    assert same_mode(case(9), beasts + normals) == normals


def test_beast_compares_with_real_short_holds_too():
    """단타 표시가 없는 실제 매매라도 3일 안에 청산했으면 단타 전적이다."""
    day = date(2026, 6, 2)
    same_day = case(1, win=True, closed_on=day, holding_days=0)
    weekend = case(2, win=False, closed_on=day, holding_days=3)
    swing = case(3, win=True, closed_on=day, holding_days=4)
    still_open = case(4, holding_days=1)
    flagged_long = case(5, beast=True, win=False, closed_on=day, holding_days=40)
    sold = case(6, side="sell", win=True, closed_on=day, holding_days=1)
    history = [same_day, weekend, swing, still_open, flagged_long, sold]
    assert [is_short_hold(c) for c in history] == [True, True, False, False, False, False]
    assert same_mode(case(9, beast=True), history) == [same_day, weekend, flagged_long]
    # 일반 상담은 그대로: 단타 표시가 붙은 것만 빠진다
    assert same_mode(case(9), history) == [same_day, weekend, swing, still_open, sold]


def test_overstay_counts_weekdays_only():
    fri = date(2026, 12, 18)
    assert overstay_days(1, fri, fri) == 0
    assert overstay_days(1, fri, date(2026, 12, 20)) == 0  # 일요일 — 아직 팔 기회가 없었다
    assert overstay_days(1, fri, date(2026, 12, 21)) == 0  # 월요일이 1거래일째
    assert overstay_days(1, fri, date(2026, 12, 22)) == 1
    assert overstay_days(2, fri, date(2026, 12, 25)) == 3
    assert overstay_days(None, fri, date(2026, 12, 25)) == 0


def test_resume_keeps_beast_mode():
    d = Decision(ticker="TSLA", side="buy", source="consult", decided_on=date(2026, 12, 1))
    d.context = {"last_close": 400.0, MODE_KEY: BEAST}
    resume_consult(d, {"last_close": 410.0}, date(2026, 12, 3))
    assert is_beast(d.context)
    assert (d.context or {})["last_close"] == 410.0


def test_situation_text_mentions_mode():
    assert "야수의 심장" in situation_text("TSLA", {MODE_KEY: BEAST})
    assert "야수의 심장" not in situation_text("TSLA", {})
