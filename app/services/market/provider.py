import logging
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from datetime import time as clock_time
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pandas as pd
import yfinance as yf


class MarketDataProvider(Protocol):
    def daily_bars(self, ticker: str, start: date, end: date) -> pd.DataFrame:
        """date 인덱스, 컬럼 close / adj_close / volume. end 포함.

        **종가가 확정된 거래일만** 돌려준다 (장중의 그날 바는 빼고). 캐시는 받은 바를
        다시 묻지 않으므로 장중 가격이 그날 종가로 굳으면 영영 안 고쳐진다.
        """
        ...

    def next_earnings(self, ticker: str) -> date | None:
        """다음 실적발표 예정일. 모르면 None (상담 시점 경고용, 과거 매매에는 쓰지 않는다)."""
        ...

    def splits(self, ticker: str) -> list[tuple[date, float]]:
        """주식 분할 이력 (분할일, 비율). 2:1 분할 = 2.0."""
        ...


log = logging.getLogger(__name__)
# 정규장 마감(16:00 ET) 뒤 이만큼 지나야 그날 일봉을 확정으로 본다 (조기 폐장일엔 더 보수적일 뿐)
SETTLE_AFTER = clock_time(16, 30)
EST = timezone(timedelta(hours=-5), "EST")


def _eastern() -> tzinfo:
    try:
        return ZoneInfo("America/New_York")
    except ZoneInfoNotFoundError:  # tz 데이터가 없는 환경: EST 고정 — 서머타임엔 1시간 더 보수적
        return EST


def settled_through(now: datetime | None = None) -> date:
    """일봉 종가가 확정된 마지막 날 (미국 동부 기준 — 서버가 어느 시간대에 있든 같다).

    장중에 yfinance는 그날 바를 '지금 가격'으로 준다. 이걸 캐시에 넣으면 그날 종가로 굳는다
    (2026-12-09 실측: 장중 SPY 바의 거래량이 평소의 1/3).
    """
    et = (now or datetime.now(UTC)).astimezone(_eastern())
    return et.date() if et.time() >= SETTLE_AFTER else et.date() - timedelta(days=1)


def us_trading_day(at: datetime) -> date:
    """그 시각의 체결이 속하는 미국 거래일. 뉴욕 시각 전날 20시(데이마켓)부터 당일 20시까지다."""
    et = at.astimezone(_eastern())
    return (et + timedelta(hours=4)).date()


RETRIES = 3
RETRY_WAIT = 1.5  # 초. Yahoo는 잠깐 429·연결 끊김이 잦아 한두 번 더 시도하면 대개 된다


def _retry[T](what: str, fn: Callable[[], T]) -> T:
    for attempt in range(1, RETRIES + 1):
        try:
            return fn()
        except Exception:
            if attempt == RETRIES:
                raise
            log.warning("%s 실패, %d번째 재시도", what, attempt, exc_info=True)
            time.sleep(RETRY_WAIT * attempt)
    raise AssertionError("unreachable")


class YahooProvider:
    def __init__(self, clock: Callable[[], datetime] | None = None):
        self.clock = clock or (lambda: datetime.now(UTC))

    def daily_bars(self, ticker: str, start: date, end: date) -> pd.DataFrame:
        end = min(end, settled_through(self.clock()))  # 장중·마감 직후의 그날 바는 받지 않는다
        if end < start:
            return pd.DataFrame(columns=["close", "adj_close", "volume"])
        raw = _retry(
            f"{ticker} 시세",
            lambda: yf.Ticker(ticker).history(
                start=start, end=end + timedelta(days=1), auto_adjust=False
            ),
        )
        if raw.empty:
            return pd.DataFrame(columns=["close", "adj_close", "volume"])
        df = pd.DataFrame(
            {
                "close": raw["Close"].astype(float),
                "adj_close": raw["Adj Close"].astype(float),
                "volume": raw["Volume"].fillna(0).astype("int64"),
            }
        )
        df.index = [ts.date() for ts in raw.index]
        # end를 줄여도 yfinance가 진행 중인 날을 붙여 줄 수 있어 한 번 더 거른다
        return df[[d <= end for d in df.index]].dropna()

    def next_earnings(self, ticker: str) -> date | None:
        try:
            dates = yf.Ticker(ticker).calendar.get("Earnings Date") or []
        except Exception:  # 비공식 API라 형식이 자주 바뀐다: 경고 하나 못 띄우는 정도로 끝낸다
            log.warning("earnings date lookup failed: %s", ticker, exc_info=True)
            return None
        upcoming = sorted(d for d in dates if isinstance(d, date) and d >= date.today())
        return upcoming[0] if upcoming else None

    def splits(self, ticker: str) -> list[tuple[date, float]]:
        raw = _retry(f"{ticker} 분할 이력", lambda: yf.Ticker(ticker).splits)
        days = [ts.date() for ts in pd.DatetimeIndex(raw.index)]
        return [(d, float(r)) for d, r in zip(days, raw.to_numpy(), strict=True) if float(r) > 0]
