"""시세 조회 + price_bars 캐시. 이미 받은 기간은 다시 요청하지 않는다."""

from datetime import date, timedelta
from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.models import PriceBar, PriceCoverage
from app.services.market.provider import MarketDataProvider, YahooProvider

BENCHMARK = "SPY"


class PriceService:
    def __init__(self, db: Session, provider: MarketDataProvider | None = None):
        self.db = db
        self.provider = provider or YahooProvider()

    def bars(self, ticker: str, start: date, end: date) -> pd.DataFrame:
        end = min(end, date.today())
        self._ensure(ticker, start, end)
        rows = self.db.execute(
            select(PriceBar.day, PriceBar.close, PriceBar.adj_close)
            .where(PriceBar.ticker == ticker, PriceBar.day >= start, PriceBar.day <= end)
            .order_by(PriceBar.day)
        ).all()
        df = pd.DataFrame(rows, columns=["day", "close", "adj_close"])
        return df.set_index("day")

    def splits(self, ticker: str) -> list[tuple[date, float]]:
        """분할 이력. 캐시에 없으면 받아서 저장한다."""
        cov = self.db.get(PriceCoverage, ticker)
        if cov is not None and cov.splits is not None:
            return _parse_splits(cov.splits)
        found = self.provider.splits(ticker)
        if cov is not None:
            cov.splits = [[d.isoformat(), r] for d, r in found]
            self.db.flush()
        return found

    def cached_bars(self, ticker: str, start: date, end: date) -> list[tuple[date, float]]:
        """캐시에 있는 (거래일, 종가)만 날짜순. 네트워크 없이 화면용 (차트)."""
        rows = self.db.execute(
            select(PriceBar.day, PriceBar.close)
            .where(PriceBar.ticker == ticker, PriceBar.day >= start, PriceBar.day <= end)
            .order_by(PriceBar.day)
        ).all()
        return [(day, float(close)) for day, close in rows]

    def last_bar(self, ticker: str) -> tuple[date, float] | None:
        """캐시에 있는 마지막 (거래일, 종가). 네트워크 없이 화면 목록용."""
        row = self.db.execute(
            select(PriceBar.day, PriceBar.close)
            .where(PriceBar.ticker == ticker)
            .order_by(PriceBar.day.desc())
            .limit(1)
        ).first()
        return (row[0], float(row[1])) if row else None

    def refresh(self, ticker: str, days: int = 10) -> None:
        """최근 며칠 시세를 받아 캐시를 오늘까지 늘린다."""
        today = date.today()
        self.bars(ticker, today - timedelta(days=days), today)

    def cached_splits(self, ticker: str) -> list[tuple[date, float]]:
        """네트워크 없이 캐시에 있는 분할 이력만 (화면 목록용)."""
        cov = self.db.get(PriceCoverage, ticker)
        return _parse_splits(cov.splits) if cov is not None and cov.splits else []

    def _ensure(self, ticker: str, start: date, end: date) -> None:
        """커버리지 밖의 **빠진 경계 구간만** 받는다 (최대 2회 요청).

        기간이 하루 늘 때마다 전체 이력을 다시 받으면 일일 cron이 yfinance 429로 직행한다.
        커버리지는 경계에서 이어 붙이므로 단일 구간이 유지되고 구멍이 생기지 않는다.

        미래 쪽 커버리지는 **실제로 받은 마지막 바**까지만 전진시킨다. 요청 끝(주말·휴장·
        아직 장이 안 끝난 날)까지 전진시키면, 그날 바가 나중에 생겨도 "이미 받았다"고 믿고
        다시 묻지 않는 유령 커버리지가 된다 (2026-12-08 실측: 장 전 cron이 12-07을 덮었다고
        표시해 월요일 종가가 영영 빠질 뻔함). 과거 쪽은 상장 전이라 빈 날이 영원하므로
        요청한 시작일로 전진해도 안전하다.
        """
        cov = self.db.get(PriceCoverage, ticker)
        if cov and cov.start <= start and cov.end >= end:
            return
        if cov is None:
            last = self._fetch(ticker, start, end)
            if last is None:
                return  # 받은 바가 없으면 커버리지를 만들지 않는다 — 다음 호출이 다시 시도
            splits = [[d.isoformat(), r] for d, r in self.provider.splits(ticker)]
            self.db.add(PriceCoverage(ticker=ticker, start=start, end=last, splits=splits))
            self.db.flush()
            return
        if start < cov.start:  # 과거 쪽 연장
            self._fetch(ticker, start, cov.start - timedelta(days=1))
            cov.start = start
        if end > cov.end:  # 미래 쪽 연장 — 새 분할은 이때만 생기므로 분할도 이때만 다시 받는다
            last = self._fetch(ticker, cov.end + timedelta(days=1), end)
            if last is not None:
                cov.end = last
                cov.splits = [[d.isoformat(), r] for d, r in self.provider.splits(ticker)]
        self.db.flush()

    def _fetch(self, ticker: str, start: date, end: date) -> date | None:
        """구간 시세를 받아 upsert (겹쳐 받아도 안전). 반환값: 받은 마지막 바의 날짜."""
        df = self.provider.daily_bars(ticker, start, end)
        if df.empty:
            return None
        # ON CONFLICT 문법은 방언별 insert가 필요하다 (시그니처는 둘 다 같음)
        bind = self.db.get_bind()
        insert = sqlite_insert if bind.dialect.name == "sqlite" else pg_insert
        stmt = insert(PriceBar).values(
            [
                {
                    "ticker": ticker,
                    "day": d,
                    "close": r.close,
                    "adj_close": r.adj_close,
                    "volume": int(r.volume),
                }
                for d, r in df.iterrows()
            ]
        )
        self.db.execute(
            stmt.on_conflict_do_update(
                index_elements=["ticker", "day"],
                set_={
                    "close": stmt.excluded.close,
                    "adj_close": stmt.excluded.adj_close,
                    "volume": stmt.excluded.volume,
                },
            )
        )
        return max(df.index)


def _parse_splits(raw: list[list[Any]]) -> list[tuple[date, float]]:
    return [(date.fromisoformat(d), float(r)) for d, r in raw]
