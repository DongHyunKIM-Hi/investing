"""미국 거래일 달력: 거래일이 넘어가는 시각(동부 20시), NYSE 휴장일 규칙, 거래일 수."""

import time
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta, timezone
from datetime import time as clock_time

import pandas as pd
import pytest

from app.services.market import calendar as mod
from app.services.market.calendar import (
    SESSION_ROLLOVER,
    holidays,
    is_trading_day,
    next_trading_day,
    session_date,
    trading_days_between,
)
from app.services.market.provider import EST

KST = timezone(timedelta(hours=9), "KST")  # 한국은 서머타임이 없어 고정 오프셋이면 된다


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def kst(*args: int) -> datetime:
    return datetime(*args, tzinfo=KST)


@pytest.fixture
def server_in_korea() -> Iterator[None]:
    """서버 시간대를 한국으로 바꾼다 (윈도에는 tzset이 없어 그 컴퓨터의 시간대 그대로).

    시간대 없는 값을 서버 시각으로 읽는 실수는 서버가 UTC인 CI에선 안 보인다 — 여기서 드러나게.
    """
    tzset = getattr(time, "tzset", None)
    with pytest.MonkeyPatch.context() as patch:
        if tzset:
            patch.setenv("TZ", "KST-9")  # POSIX 표기(UTC+9) — tz 데이터가 없어도 통한다
            tzset()
        yield
    if tzset:
        tzset()  # TZ를 되돌린 뒤 다시 읽힌다


@pytest.mark.parametrize(
    ("at", "expected"),
    [
        # 겨울(EST): 동부 20시 = UTC 01시 = 한국 10시
        (kst(2026, 12, 23, 0, 30), date(2026, 12, 22)),  # 동부 22일 10:30 — 한국은 이미 23일
        (kst(2026, 12, 23, 9, 59), date(2026, 12, 22)),  # 동부 19:59
        (kst(2026, 12, 23, 10, 0), date(2026, 12, 23)),  # 동부 20:00 — 여기서 넘어간다
        (kst(2026, 12, 23, 10, 5), date(2026, 12, 23)),  # 한국 낮 주간거래
        (utc(2026, 12, 23, 0, 59), date(2026, 12, 22)),
        (utc(2026, 12, 23, 1, 0), date(2026, 12, 23)),
        (utc(2026, 12, 23, 6, 0), date(2026, 12, 23)),  # 동부 23일 01:00 — 자정을 지나도 그대로
        (utc(2026, 12, 23, 21, 0), date(2026, 12, 23)),  # 동부 16:00 정규장 마감
        # 여름(EDT): 동부 20시 = UTC 00시 = 한국 09시
        (kst(2026, 7, 1, 8, 59), date(2026, 6, 30)),
        (kst(2026, 7, 1, 9, 0), date(2026, 7, 1)),
        (utc(2026, 6, 30, 23, 59), date(2026, 6, 30)),
        (utc(2026, 7, 1, 0, 0), date(2026, 7, 1)),
    ],
)
def test_session_date_rolls_over_at_8pm_eastern(at: datetime, expected: date) -> None:
    assert SESSION_ROLLOVER == clock_time(20, 0)
    assert session_date(at) == expected


def test_session_date_reads_naive_as_utc(server_in_korea: None) -> None:
    # 시간대 없이 읽힌 DB 값은 UTC다 (models.UTCDateTime). 서버가 한국 시간대여도 같아야 한다
    assert session_date(datetime(2026, 12, 23, 0, 59)) == date(2026, 12, 22)
    assert session_date(datetime(2026, 12, 23, 1, 0)) == date(2026, 12, 23)
    # verdict_detail["judged_at"] 모양
    assert session_date(datetime.fromisoformat("2026-12-23T01:05:00+00:00")) == date(2026, 12, 23)


def test_session_date_without_tz_data_rolls_over_an_hour_late_in_summer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mod, "_eastern", lambda: EST)
    assert session_date(utc(2026, 7, 1, 0, 0)) == date(2026, 6, 30)  # 19:00 EST로 계산
    assert session_date(utc(2026, 7, 1, 1, 0)) == date(2026, 7, 1)
    assert session_date(utc(2026, 12, 23, 1, 0)) == date(2026, 12, 23)  # 겨울은 그대로


@pytest.mark.parametrize(
    ("year", "closed"),
    [
        # 2022: 새해 첫날이 토요일 → 휴장 없음. 준틴스·성탄절은 일요일 → 월요일(06-20, 12-26)
        (2022, "01-17 02-21 04-15 05-30 06-20 07-04 09-05 11-24 12-26"),
        # 2025: 01-09는 국가 추모일(규칙 밖 임시 휴장)
        (2025, "01-01 01-09 01-20 02-17 04-18 05-26 06-19 07-04 09-01 11-27 12-25"),
        # 2026: 독립기념일이 토요일 → 금요일(07-03)
        (2026, "01-01 01-19 02-16 04-03 05-25 06-19 07-03 09-07 11-26 12-25"),
        # 2027: 준틴스 토 → 금(06-18), 독립기념일 일 → 월(07-05), 성탄절 토 → 금(12-24)
        (2027, "01-01 01-18 02-15 03-26 05-31 06-18 07-05 09-06 11-25 12-24"),
        # 2028: 새해 첫날이 토요일 → 휴장 없음
        (2028, "01-17 02-21 04-14 05-29 06-19 07-04 09-04 11-23 12-25"),
    ],
)
def test_closures_match_nyse_schedule(year: int, closed: str) -> None:
    assert holidays(year) == {date.fromisoformat(f"{year}-{md}") for md in closed.split()}


def test_new_year_on_saturday_closes_nothing() -> None:
    # 2022-01-01·2028-01-01은 토요일: 그 금요일(12-31)은 한 해의 마지막 영업일이라 연다
    for eve in (date(2021, 12, 31), date(2027, 12, 31)):
        assert is_trading_day(eve)
        assert next_trading_day(eve + timedelta(days=1)) == eve + timedelta(days=3)  # 월요일
    assert not is_trading_day(date(2023, 1, 2))  # 일요일이면 월요일에 쉰다


def test_closures_stay_inside_their_year() -> None:
    # is_trading_day는 holidays(d.year)만 본다 — 대신 쉬는 날이 해를 넘어가면 놓친다
    for year in range(2000, 2101):
        assert all(d.year == year and d.weekday() < 5 for d in holidays(year)), year


def test_juneteenth_is_a_closure_since_2022() -> None:
    assert is_trading_day(date(2021, 6, 18))  # 2021-06-19는 토요일. 그해엔 아직 쉬지 않았다
    assert date(2021, 6, 18) not in holidays(2021) and len(holidays(2021)) == 9


def test_good_friday_in_early_late_and_corrected_years() -> None:
    # 부활절이 이른 해(2035-03-25)·가장 늦은 해(2038-04-25),
    # 알고리즘의 보정(m=1)이 걸리는 해(2049·2076)
    for friday in (date(2035, 3, 23), date(2038, 4, 23), date(2049, 4, 16), date(2076, 4, 17)):
        assert friday in holidays(friday.year)


def test_is_trading_day() -> None:
    assert is_trading_day(date(2026, 12, 23))
    assert not is_trading_day(date(2026, 12, 26))  # 토요일
    assert not is_trading_day(date(2026, 12, 25))  # 성탄절
    assert not is_trading_day(date(2025, 1, 9))  # 국가 추모일
    # 조기 폐장일(오후 1시 마감)은 거래일: 추수감사절 다음 날, 성탄절 전날
    assert is_trading_day(date(2026, 11, 27)) and is_trading_day(date(2026, 12, 24))


def test_date_functions_reject_a_datetime() -> None:
    # datetime은 date의 하위 클래스라 타입 검사를 통과하지만 date와 같다고 나오지 않는다.
    # 막지 않으면 휴장일을 못 찾아 성탄절이 거래일로 나온다 (pandas Timestamp도 datetime이다)
    for christmas in (datetime(2026, 12, 25), utc(2026, 12, 25), pd.Timestamp("2026-12-25")):
        with pytest.raises(TypeError, match="session_date"):
            is_trading_day(christmas)
        with pytest.raises(TypeError, match="session_date"):
            next_trading_day(christmas)
    # 막기 전엔 성탄절까지 세어 1이 아니라 2가 나왔다
    with pytest.raises(TypeError, match="session_date"):
        trading_days_between(datetime(2026, 12, 24), datetime(2026, 12, 28))
    # 하루가 안 되는 간격은 is_trading_day까지 가지 않는다 (날짜로는 1, 시각으로는 0)
    with pytest.raises(TypeError, match="session_date"):
        trading_days_between(datetime(2026, 12, 22, 23, 0), datetime(2026, 12, 23, 22, 0))
    # 한쪽만 시각이어도 같은 안내가 나온다
    with pytest.raises(TypeError, match="session_date"):
        trading_days_between(date(2026, 12, 24), datetime(2026, 12, 28))
    with pytest.raises(TypeError, match="session_date"):
        trading_days_between(datetime(2026, 12, 24), date(2026, 12, 28))


def test_next_trading_day_skips_weekends_and_closures() -> None:
    assert next_trading_day(date(2026, 12, 23)) == date(2026, 12, 23)  # 거래일이면 그날
    # 금요일(12-18) 동부 20:30 → 토요일 거래일 → 월요일
    saturday = session_date(utc(2026, 12, 19, 1, 30))
    assert saturday == date(2026, 12, 19) and next_trading_day(saturday) == date(2026, 12, 21)
    # 목요일(12-24) 동부 20:30 → 성탄절 → 월요일
    christmas = session_date(utc(2026, 12, 25, 1, 30))
    assert christmas == date(2026, 12, 25) and next_trading_day(christmas) == date(2026, 12, 28)
    assert next_trading_day(date(2026, 4, 3)) == date(2026, 4, 6)  # 성금요일 → 월요일
    assert next_trading_day(date(2026, 1, 17)) == date(2026, 1, 20)  # 토 → 월요일은 킹 데이 → 화


def test_trading_days_between_counts_after_start_through_end() -> None:
    fri = date(2026, 12, 18)
    assert trading_days_between(fri, fri) == 0
    assert trading_days_between(date(2026, 12, 22), fri) == 0  # end가 앞이면 0 — 거꾸로 세지 않는다
    assert trading_days_between(fri, date(2026, 12, 20)) == 0  # 일요일 — 주말엔 거래일이 없다
    assert trading_days_between(fri, date(2026, 12, 21)) == 1  # 월요일이 1거래일째
    assert trading_days_between(fri, date(2026, 12, 22)) == 2
    assert trading_days_between(date(2026, 12, 19), date(2026, 12, 21)) == 1  # 토요일에서 세도 같다
    # 성탄절(금)을 건너뛴다: 평일로만 세면 2
    assert trading_days_between(date(2026, 12, 24), date(2026, 12, 28)) == 1
    assert trading_days_between(date(2026, 12, 23), date(2026, 12, 25)) == 1  # 12-24 하루
    # 새해 첫날(금)도
    assert trading_days_between(date(2026, 12, 31), date(2027, 1, 4)) == 1
    # 둘 다 걸치면: 12-21~24, 12-28~31, 01-04 (평일로만 세면 11)
    assert trading_days_between(fri, date(2027, 1, 4)) == 9
    # 두 해에 걸쳐: 평일 514일 - 휴장 19일. 2025-01-02~2026-12-22의 실제 SPY 일봉 수와 같다
    assert trading_days_between(date(2025, 1, 1), date(2026, 12, 22)) == 495
