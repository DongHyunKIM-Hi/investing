"""YahooProvider는 종가가 확정된 거래일의 바만 준다 — 네트워크 없이 yf.Ticker를 바꿔 끼워 검사."""

from datetime import UTC, date, datetime
from typing import Any

import pandas as pd
import pytest

from app.services.market import provider as mod
from app.services.market.provider import EST, YahooProvider, settled_through


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (utc(2026, 12, 9, 16, 17), date(2026, 12, 8)),  # 11:17 ET 장중 → 전날까지
        (utc(2026, 12, 9, 21, 15), date(2026, 12, 8)),  # 16:15 ET 마감 직후 → 아직
        (utc(2026, 12, 9, 21, 31), date(2026, 12, 9)),  # 16:31 ET → 그날 확정
        (utc(2026, 12, 9, 23, 0), date(2026, 12, 9)),  # 한국 아침 8시 = 18:00 ET
        (utc(2026, 12, 10, 3, 0), date(2026, 12, 9)),  # 동부 자정 전 (UTC로는 다음 날)
        (utc(2026, 7, 1, 20, 15), date(2026, 6, 30)),  # 서머타임 16:15 EDT
        (utc(2026, 7, 1, 20, 31), date(2026, 7, 1)),  # 서머타임 16:31 EDT
    ],
)
def test_settled_through_uses_us_eastern_close(now: datetime, expected: date) -> None:
    assert settled_through(now) == expected


def test_settled_through_without_tz_data_is_more_conservative(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mod, "_eastern", lambda: EST)
    assert settled_through(utc(2026, 7, 1, 20, 31)) == date(2026, 6, 30)  # 15:31 EST로 계산
    assert settled_through(utc(2026, 7, 1, 21, 31)) == date(2026, 7, 1)


class FakeTicker:
    """요청 구간과 상관없이 12-07~12-09 바를 준다 (12-09는 장중 가격). 요청을 기록한다."""

    calls: list[dict[str, Any]] = []

    def __init__(self, symbol: str):
        self.symbol = symbol

    def history(self, **kw: Any) -> pd.DataFrame:
        FakeTicker.calls.append(kw)
        idx = pd.DatetimeIndex(["2026-12-07", "2026-12-08", "2026-12-09"]).tz_localize(
            "America/New_York"
        )
        return pd.DataFrame(
            {"Close": [721.14, 724.36, 725.06], "Adj Close": [721.14, 724.36, 725.06]}
            | {"Volume": [40_041_200, 33_637_600, 10_404_225]},
            index=idx,
        )


@pytest.fixture
def fake_yf(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    FakeTicker.calls = []
    monkeypatch.setattr(mod.yf, "Ticker", FakeTicker)
    return FakeTicker.calls


def test_intraday_bar_is_dropped(fake_yf: list[dict[str, Any]]) -> None:
    p = YahooProvider(clock=lambda: utc(2026, 12, 9, 16, 17))  # 11:17 ET
    df = p.daily_bars("SPY", date(2026, 12, 7), date(2026, 12, 9))
    assert list(df.index) == [date(2026, 12, 7), date(2026, 12, 8)]
    assert fake_yf[-1]["end"] == date(2026, 12, 9)  # 요청 끝도 12-08(포함)로 줄였다


def test_settled_bar_is_kept(fake_yf: list[dict[str, Any]]) -> None:
    p = YahooProvider(clock=lambda: utc(2026, 12, 9, 23, 0))  # 18:00 ET
    df = p.daily_bars("SPY", date(2026, 12, 7), date(2026, 12, 9))
    assert list(df.index)[-1] == date(2026, 12, 9)


def test_nothing_settled_in_range_skips_the_request(fake_yf: list[dict[str, Any]]) -> None:
    p = YahooProvider(clock=lambda: utc(2026, 12, 9, 16, 17))
    df = p.daily_bars("SPY", date(2026, 12, 9), date(2026, 12, 9))
    assert df.empty and list(df.columns) == ["close", "adj_close", "volume"]
    assert fake_yf == []
