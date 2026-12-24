"""미국 거래일 달력 (순수 함수): 어느 거래일에 속하나, 장이 여는 날인가, 거래일로 며칠인가.

휴장일은 표가 아니라 규칙으로 계산한다 (NYSE Rule 7.2) — 해가 바뀌어도 고칠 것이 없다.
규칙에 없는 임시 휴장(국가 추모일 등)만 SPECIAL_CLOSURES에 손으로 더한다.
조기 폐장일(오후 1시 마감)은 거래일로 센다.
날짜를 받는 함수에 시각(datetime)을 넘기면 TypeError — 시각은 session_date로 거래일부터 구한다.
"""

from datetime import UTC, date, datetime, time, timedelta
from functools import cache

from app.services.market.provider import _eastern

# 증권사의 미국 거래일 D는 D일 애프터마켓이 끝나는 동부 20시(19:50~20:00)까지다.
# 그 뒤에 낸 주문(한국 낮의 주간거래)은 D+1 거래일에 속한다
SESSION_ROLLOVER = time(20, 0)
ONE_DAY = timedelta(days=1)
MON, THU, SAT, SUN = 0, 3, 5, 6
# 규칙에 없는 하루 휴장. 2025년 전의 것(2018-12-05 등)은 넣지 않았다
SPECIAL_CLOSURES = frozenset({date(2025, 1, 9)})  # 카터 전 대통령 국가 추모일


def session_date(at: datetime) -> date:
    """그 순간이 속하는 미국 거래일: 동부 날짜, 동부 20시부터는 다음 날.

    시간대가 붙은 값은 어느 시간대든 받는다. 시간대 없는 값은 UTC로 본다 — DB가 UTC로 저장하고
    SQLite는 시간대를 떼고 돌려주기 때문 (models.UTCDateTime과 같은 규칙). 한국 시각이면
    시간대를 붙여서 넘길 것.
    주말·휴장일이 나올 수 있다 (금요일 20시 뒤 → 토요일). 실제 거래일은 next_trading_day로.
    tz 데이터가 없는 환경에선 EST 고정이라 서머타임 동안 경계가 1시간 늦다.
    """
    if at.utcoffset() is None:
        at = at.replace(tzinfo=UTC)
    et = at.astimezone(_eastern())
    return et.date() + ONE_DAY if et.time() >= SESSION_ROLLOVER else et.date()


def _easter(year: int) -> date:
    """부활절 일요일 (그레고리력, 작자 미상 알고리즘 — Meeus/Jones/Butcher)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    el = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * el) // 451
    month, day = divmod(h + el - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """그 달의 n번째 요일 (월요일=0)."""
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _observed(holiday: date) -> date | None:
    """날짜가 정해진 휴일이 주말이면 대신 쉬는 날: 일요일 → 월요일, 토요일 → 금요일.

    새해 첫날이 토요일이면 그 금요일(12-31)이 한 해의 마지막 영업일이라 쉬지 않는다 → None
    (2021-12-31에 열었고 다음은 2027-12-31). 그래서 대신 쉬는 날이 다른 해로 넘어가지 않는다.
    """
    if holiday.weekday() == SUN:
        return holiday + ONE_DAY
    if holiday.weekday() == SAT:
        return None if (holiday.month, holiday.day) == (1, 1) else holiday - ONE_DAY
    return holiday


@cache
def holidays(year: int) -> frozenset[date]:
    """그 해에 NYSE가 하루 종일 쉬는 날 (주말은 뺀다). 모두 그 해 안의 평일이다."""
    fixed = [date(year, 1, 1), date(year, 7, 4), date(year, 12, 25)]  # 새해 첫날·독립기념일·성탄절
    if year >= 2022:  # 준틴스는 2022년부터 쉰다
        fixed.append(date(year, 6, 19))
    may_end = date(year, 5, 31)
    closed = {
        _nth_weekday(year, 1, MON, 3),  # 마틴 루서 킹 데이: 1월 셋째 월요일
        _nth_weekday(year, 2, MON, 3),  # 워싱턴 탄생일: 2월 셋째 월요일
        _easter(year) - 2 * ONE_DAY,  # 성금요일
        may_end - timedelta(days=may_end.weekday()),  # 메모리얼 데이: 5월 마지막 월요일
        _nth_weekday(year, 9, MON, 1),  # 노동절: 9월 첫째 월요일
        _nth_weekday(year, 11, THU, 4),  # 추수감사절: 11월 넷째 목요일
    }
    closed |= {day for h in fixed if (day := _observed(h))}
    closed |= {d for d in SPECIAL_CLOSURES if d.year == year}
    return frozenset(closed)


def _date_only(d: date) -> None:
    """날짜 자리에 시각(datetime)이 오면 막는다.

    datetime은 date의 하위 클래스라 타입 검사를 통과하지만 date와 같다고 나오지 않는다 —
    그대로 두면 휴장일을 못 찾아 성탄절이 거래일로 나온다. pandas Timestamp도 datetime이다.
    """
    if isinstance(d, datetime):
        raise TypeError(f"날짜 자리에 시각이 왔다: {d!r} — session_date로 거래일부터 구할 것")


def is_trading_day(d: date) -> bool:
    """NYSE가 여는 날인가: 평일이고 휴장일이 아니다 (조기 폐장일도 거래일)."""
    _date_only(d)
    return d.weekday() < SAT and d not in holidays(d.year)


def next_trading_day(d: date) -> date:
    """d가 거래일이면 d, 아니면 그 뒤 첫 거래일."""
    while not is_trading_day(d):
        d += ONE_DAY
    return d


def trading_days_between(start: date, end: date) -> int:
    """start 다음 날부터 end까지의 거래일 수 (start는 안 세고 end는 센다). end가 같거나 앞이면 0."""
    # 간격이 하루가 안 되면 is_trading_day를 거치지 않는다 — 시각은 여기서 막는다
    _date_only(start)
    _date_only(end)
    days = (end - start).days
    return sum(1 for i in range(1, days + 1) if is_trading_day(start + timedelta(days=i)))
