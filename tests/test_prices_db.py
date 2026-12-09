"""시세 캐시 증분 페치 — 전체 이력 재요청이 없음을 고정한다. 테스트 전용 Postgres 필요."""

from datetime import UTC, date, datetime

import pandas as pd
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import PriceBar, PriceCoverage
from app.services.market import provider as provider_mod
from app.services.market.prices import PriceService
from app.services.market.provider import YahooProvider
from tests.fakes import FakeProvider

T = "ZZZT"  # 실존하지 않는 테스트 전용 티커


def service(db: Session) -> tuple[PriceService, FakeProvider]:
    fake = FakeProvider()
    return PriceService(db, provider=fake), fake


def bar_count(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(PriceBar).where(PriceBar.ticker == T)) or 0


def test_initial_fetch_then_cache_hit(db_session: Session):
    prices, fake = service(db_session)
    df = prices.bars(T, date(2026, 1, 5), date(2026, 2, 27))
    assert not df.empty
    assert fake.calls == [(date(2026, 1, 5), date(2026, 2, 27))]
    cov = db_session.get(PriceCoverage, T)
    assert cov is not None and (cov.start, cov.end) == (date(2026, 1, 5), date(2026, 2, 27))
    # 덮인 구간 재요청: 네트워크 호출 없음
    prices.bars(T, date(2026, 1, 12), date(2026, 2, 13))
    assert len(fake.calls) == 1


def test_forward_extension_fetches_only_the_gap(db_session: Session):
    prices, fake = service(db_session)
    prices.bars(T, date(2026, 1, 5), date(2026, 2, 27))
    before = bar_count(db_session)
    # 하루 연장해도 전체 이력을 다시 받지 않는다 — 빠진 경계 구간만
    prices.bars(T, date(2026, 1, 5), date(2026, 3, 2))
    assert fake.calls[-1] == (date(2026, 2, 28), date(2026, 3, 2))
    assert len(fake.calls) == 2
    assert bar_count(db_session) == before + 1  # 3/2 월요일 하루
    cov = db_session.get(PriceCoverage, T)
    assert cov is not None and cov.end == date(2026, 3, 2)


def test_backward_extension_keeps_splits(db_session: Session):
    prices, fake = service(db_session)
    prices.bars(T, date(2026, 2, 2), date(2026, 2, 27))
    assert fake.splits_calls == 1  # 최초 1회
    prices.bars(T, date(2026, 1, 5), date(2026, 2, 27))
    assert fake.calls[-1] == (date(2026, 1, 5), date(2026, 2, 1))
    assert fake.splits_calls == 1  # 과거 쪽 연장에서는 분할을 다시 받지 않는다


def test_forward_extension_refreshes_splits(db_session: Session):
    prices, fake = service(db_session)
    prices.bars(T, date(2026, 1, 5), date(2026, 2, 27))
    prices.bars(T, date(2026, 1, 5), date(2026, 3, 13))
    assert fake.splits_calls == 2  # 새 분할은 미래 쪽에서만 생긴다


def test_both_side_extension_is_two_gap_requests(db_session: Session):
    prices, fake = service(db_session)
    prices.bars(T, date(2026, 2, 2), date(2026, 2, 13))
    prices.bars(T, date(2026, 1, 5), date(2026, 3, 2))
    assert fake.calls[1:] == [
        (date(2026, 1, 5), date(2026, 2, 1)),
        (date(2026, 2, 14), date(2026, 3, 2)),
    ]
    cov = db_session.get(PriceCoverage, T)
    assert cov is not None and (cov.start, cov.end) == (date(2026, 1, 5), date(2026, 3, 2))


def test_forward_extension_with_no_bars_yet_stays_retryable(db_session: Session):
    """장 전·주말에 늘린 요청이 '받았다'로 굳지 않는다 (2026-12-08 운영 사고 회귀).

    커버리지 끝이 요청 끝까지 전진하면, 아직 안 생긴 날의 바가 나중에 생겨도 다시 묻지 않는다.
    """
    prices, fake = service(db_session)
    prices.bars(T, date(2026, 1, 5), date(2026, 2, 27))  # 금요일까지
    prices.bars(T, date(2026, 1, 5), date(2026, 3, 1))  # 일요일까지 요청 → 새 바 없음
    cov = db_session.get(PriceCoverage, T)
    assert cov is not None and cov.end == date(2026, 2, 27)  # 금요일에 머문다
    assert fake.calls[-1] == (date(2026, 2, 28), date(2026, 3, 1))
    # 월요일 장 마감 뒤: 빠졌던 구간부터 다시 물어 월요일 바가 들어온다
    df = prices.bars(T, date(2026, 1, 5), date(2026, 3, 2))
    assert fake.calls[-1] == (date(2026, 2, 28), date(2026, 3, 2))
    assert df.index.max() == date(2026, 3, 2)
    cov = db_session.get(PriceCoverage, T)
    assert cov is not None and cov.end == date(2026, 3, 2)


def test_intraday_price_never_freezes_as_close(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    """장중에 받은 시세가 그날 종가로 캐시에 굳지 않는다 (2026-12-09 장중 실측 회귀).

    장중엔 그날 바를 받지 않고, 마감 뒤 다음 요청에서 확정 종가가 들어온다.
    """
    live = {"close": 725.06}  # 장중 가격 → 마감 뒤 종가로 바뀐다

    class Ticker:
        def __init__(self, symbol: str):
            pass

        splits = pd.Series(dtype=float)  # 분할 없음

        def history(self, start: date, end: date, **_: object) -> pd.DataFrame:
            days = [d for d in pd.bdate_range(start, end) if d.date() < end]
            px = [live["close"] if d.date() == date(2026, 12, 9) else 700.0 for d in days]
            idx = pd.DatetimeIndex(days).tz_localize("America/New_York")
            return pd.DataFrame({"Close": px, "Adj Close": px, "Volume": 1}, index=idx)

    monkeypatch.setattr(provider_mod.yf, "Ticker", Ticker)
    now = {"t": datetime(2026, 12, 9, 16, 17, tzinfo=UTC)}  # 11:17 ET
    prices = PriceService(db_session, provider=YahooProvider(clock=lambda: now["t"]))

    df = prices.bars(T, date(2026, 12, 1), date(2026, 12, 9))
    assert df.index.max() == date(2026, 12, 8)
    cov = db_session.get(PriceCoverage, T)
    assert cov is not None and cov.end == date(2026, 12, 8)

    live["close"] = 727.50
    now["t"] = datetime(2026, 12, 9, 23, 0, tzinfo=UTC)  # 18:00 ET (한국 아침 8시)
    df = prices.bars(T, date(2026, 12, 1), date(2026, 12, 9))
    assert df["close"].iloc[-1] == 727.50 and df.index.max() == date(2026, 12, 9)


def test_initial_fetch_with_no_data_creates_no_coverage(db_session: Session):
    prices, _ = service(db_session)
    assert prices.bars(T, date(2026, 2, 28), date(2026, 3, 1)).empty  # 주말만
    assert db_session.get(PriceCoverage, T) is None  # 유령 커버리지를 만들지 않는다
    prices.bars(T, date(2026, 2, 23), date(2026, 3, 1))  # 다음 요청이 다시 시도
    cov = db_session.get(PriceCoverage, T)
    assert cov is not None and cov.end == date(2026, 2, 27)


def test_refetch_over_existing_bars_upserts(db_session: Session):
    """커버리지를 잃어도(겹쳐 받아도) upsert라 중복·오류 없이 수렴한다."""
    prices, _ = service(db_session)
    prices.bars(T, date(2026, 1, 5), date(2026, 2, 27))
    before = bar_count(db_session)
    cov = db_session.get(PriceCoverage, T)
    assert cov is not None
    db_session.delete(cov)
    db_session.flush()
    prices2, _ = service(db_session)
    df = prices2.bars(T, date(2026, 1, 5), date(2026, 2, 27))
    assert bar_count(db_session) == before == len(df)
