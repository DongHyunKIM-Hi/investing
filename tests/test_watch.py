from datetime import date

from app.services.watch import check_position, sort_watches

TODAY = date(2026, 10, 28)
OPENED = date(2026, 9, 1)
PLAN = {"decision_id": 1, "target_price": 60.0, "stop_price": 40.0, "horizon_days": 30}


def levels(w) -> list[str]:
    return [a.level for a in w.alerts]


def texts(w) -> str:
    return " | ".join(a.text for a in w.alerts)


def test_stop_breached_is_high():
    w = check_position("IONQ", 10, 50.0, OPENED, 38.0, TODAY, PLAN, TODAY)
    assert "high" in levels(w) and "손절가 $40 아래" in texts(w)
    assert w.position_return == -0.24 and w.held_days == 57


def test_target_hit_is_good_and_horizon_overrun_is_mid():
    w = check_position("IONQ", 10, 50.0, OPENED, 61.0, TODAY, PLAN, TODAY)
    assert "good" in levels(w) and "목표가 $60에 도달" in texts(w)
    assert "보유 기간 30일을 넘겼어요 (현재 57일)" in texts(w)


def test_horizon_counts_from_plan_date_not_oldest_lot():
    plan = {**PLAN, "decided_on": "2026-10-20"}  # 오래된 lot(9/1)에 최근 상담으로 추가 매수
    w = check_position("IONQ", 10, 50.0, OPENED, 50.0, TODAY, plan, TODAY)
    assert "보유 기간" not in texts(w)


def test_near_levels_are_mid():
    near_stop = check_position("A", 1, 50.0, TODAY, 41.0, TODAY, PLAN, TODAY)
    assert "손절가 $40에 가까워요" in texts(near_stop)
    near_target = check_position("A", 1, 50.0, TODAY, 58.5, TODAY, PLAN, TODAY)
    assert "목표가 $60에 가까워요" in texts(near_target)


def test_no_plan_and_big_loss():
    w = check_position("A", 1, 50.0, OPENED, 39.0, TODAY, None, TODAY)
    assert levels(w) == ["info", "high"]
    calm = check_position("A", 1, 50.0, OPENED, 55.0, TODAY, None, TODAY)
    assert levels(calm) == ["info"]


def test_plan_without_stop():
    w = check_position("A", 1, 50.0, TODAY, 39.0, TODAY, {"target_price": 60.0}, TODAY)
    assert "손절가 없이 들고 있어요" in texts(
        w
    ) and "평가 손실 -22.0%인데 손절 기준이 없어요" in texts(w)


def test_no_price_still_checks_plan_shape():
    w = check_position("A", 1, 50.0, OPENED, None, None, PLAN, TODAY)
    assert w.position_return is None and levels(w) == ["mid"]  # 기간 초과만


def test_sort_urgent_first_then_worst_return():
    breached = check_position("A", 1, 50.0, OPENED, 38.0, TODAY, PLAN, TODAY)
    fine = check_position("B", 1, 50.0, TODAY, 52.0, TODAY, PLAN, TODAY)
    noplan_loss = check_position("C", 1, 50.0, OPENED, 30.0, TODAY, None, TODAY)
    noplan_ok = check_position("D", 1, 50.0, OPENED, 51.0, TODAY, None, TODAY)
    # 급한 둘(A·C) 중에서는 손실이 큰 C가 먼저
    order = [w.ticker for w in sort_watches([fine, noplan_ok, noplan_loss, breached])]
    assert order == ["C", "A", "D", "B"]


def test_day_trade_held_past_its_plan_is_urgent():
    """단타가 장투로 바뀌는 순간을 가장 먼저 띄운다. 주말은 넘긴 것으로 세지 않는다."""
    plan = {**PLAN, "horizon_days": 1, "mode": "beast", "decided_on": "2026-10-23"}  # 금요일
    monday = check_position(
        "SOXL", 10, 50.0, date(2026, 10, 23), 50.0, None, plan, date(2026, 10, 26)
    )
    assert "단타" not in texts(monday) and "보유 기간" not in texts(monday)
    late = check_position("SOXL", 10, 50.0, date(2026, 10, 23), 50.0, None, plan, TODAY)
    assert levels(late) == ["high"] and "1일 단타로 들어갔는데 2거래일을 더" in texts(late)
    assert late.urgency == 0
    normal = check_position(
        "SOXL", 10, 50.0, date(2026, 10, 23), 50.0, None, {**plan, "mode": None}, TODAY
    )
    assert levels(normal) == ["mid"] and "보유 기간 1일을 넘겼어요" in texts(normal)


# ---- 습관 알림: 이만큼 든 내 매수는 과거에 어떻게 끝났나 ----


def profile(n: int, wins: int, median: float | None = -0.18, key: str = "d31") -> dict:
    from app.services.engine.verdict import Stats

    return {key: Stats(n, wins, wins / n if n else None, None, median)}


def test_habit_alert_states_my_history_for_a_losing_long_hold():
    w = check_position(
        "IONQ", 10, 50.0, date(2026, 9, 17), 43.85, TODAY, PLAN, TODAY, hold_profile=profile(20, 5)
    )
    assert w.alerts[-1].level == "mid"
    assert w.alerts[-1].text == (
        "41일째 들고 있고 지금 -12.3%예요. 과거에 31일 넘게 든 내 매수 20건 중 "
        "수익으로 끝난 건 5건(25%), 보통 -18.0%였어요."
    )
    # 사실만 말한다: 하라·말라는 말이 없다
    assert not any(word in w.alerts[-1].text for word in ("하세요", "파세요", "사세요", "해야"))


def test_habit_alert_is_appended_after_existing_alerts():
    args = ("IONQ", 10, 50.0, OPENED, 38.0, TODAY, PLAN, TODAY)
    before = check_position(*args)
    after = check_position(*args, hold_profile=profile(20, 5))
    assert after.alerts[: len(before.alerts)] == before.alerts
    assert len(after.alerts) == len(before.alerts) + 1
    assert after.urgency == before.urgency == 0


def test_habit_alert_needs_a_loss_samples_and_a_losing_record():
    def habit(last: float, prof: dict, opened: date = OPENED) -> list[str]:
        w = check_position("A", 1, 50.0, opened, last, TODAY, PLAN, TODAY, hold_profile=prof)
        return [a.text for a in w.alerts if "과거에" in a.text]

    assert habit(45.0, profile(4, 1))  # 손실 중 + 4건 중 1건 수익
    assert not habit(50.0, profile(4, 1))  # 본전
    assert not habit(55.0, profile(4, 1))  # 수익 중
    assert not habit(45.0, profile(2, 0))  # 표본 2건
    assert not habit(45.0, profile(4, 2))  # 승률 50%는 절반 미만이 아니다
    assert not habit(45.0, {})  # 그 구간에 끝난 매매가 없음
    assert not habit(45.0, profile(4, 1), opened=date(2026, 10, 20))  # 8일째: 다른 구간
    assert habit(45.0, profile(4, 1, key="d4_10"), opened=date(2026, 10, 20))


def test_habit_alert_without_price_or_median():
    no_price = check_position(
        "A", 1, 50.0, OPENED, None, None, PLAN, TODAY, hold_profile=profile(9, 1)
    )
    assert levels(no_price) == ["mid"]  # 기간 초과만 (손익을 모르면 습관 알림 없음)
    w = check_position(
        "A", 1, 50.0, OPENED, 45.0, TODAY, PLAN, TODAY, hold_profile=profile(3, 1, median=None)
    )
    assert w.alerts[-1].text.endswith("내 매수 3건 중 수익으로 끝난 건 1건(33%)였어요.")


def test_habit_alert_on_the_day_of_purchase():
    w = check_position(
        "A", 1, 50.0, TODAY, 49.0, TODAY, PLAN, TODAY, hold_profile=profile(5, 1, -0.02, "d0")
    )
    assert w.alerts[-1].text.startswith(
        "오늘 샀고 지금 -2.0%예요. 과거에 산 날 바로 판 내 매수 5건"
    )


def test_habit_alert_never_reads_minus_zero():
    """몇 센트 아래(-0.03%)는 화면에 '-0.0%'로 보인다. 보이는 숫자가 손실일 때만 알린다."""

    def habit(last: float) -> list[str]:
        w = check_position(
            "A", 1, 100.0, OPENED, last, TODAY, None, TODAY, hold_profile=profile(20, 5)
        )
        return [a.text for a in w.alerts if "과거에" in a.text]

    assert not habit(99.97)
    assert not habit(99.951)  # -0.049% → 여전히 -0.0%
    shown = habit(99.9)
    assert len(shown) == 1 and "지금 -0.1%예요" in shown[0]
    # 알림이 없으면 급한 정도도 그대로다 (계획 없는 종목의 안내만)
    prof = profile(20, 5)
    w = check_position("A", 1, 100.0, OPENED, 99.97, TODAY, None, TODAY, hold_profile=prof)
    assert levels(w) == ["info"] and w.urgency == 3


def test_habit_alert_names_whose_history_it_is():
    """봇 장부의 보유 종목에 '내 매수'라고 하면 사실이 아니다."""
    args = ("IONQ", 10, 50.0, date(2026, 9, 17), 43.85, TODAY, PLAN, TODAY)
    mine = check_position(*args, hold_profile=profile(20, 5))
    bot = check_position(*args, hold_profile=profile(20, 5), whose="봇")
    assert "31일 넘게 든 내 매수 20건 중" in mine.alerts[-1].text
    assert "31일 넘게 든 봇 매수 20건 중" in bot.alerts[-1].text
    assert "내 매수" not in bot.alerts[-1].text
