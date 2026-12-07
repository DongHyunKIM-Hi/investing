"""통합 테스트용 가짜: 시세 공급자(결정적 합성 시세 + 호출 기록), 상담 LLM(각본 큐)."""

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

import pandas as pd

from app.services.llm.consult import Turn


class FakeProvider:
    """결정적 합성 일봉. 가격은 날짜에만 의존해 몇 번을 받아도 같다. 호출 구간을 기록한다."""

    def __init__(self, splits: list[tuple[date, float]] | None = None):
        self.calls: list[tuple[date, date]] = []
        self.splits_calls = 0
        self._splits = splits or []

    def daily_bars(self, ticker: str, start: date, end: date) -> pd.DataFrame:
        self.calls.append((start, end))
        days = [d.date() for d in pd.bdate_range(start, end)]
        if not days:
            return pd.DataFrame(columns=["close", "adj_close", "volume"])
        px = [100.0 + (d.toordinal() % 60) * 0.5 for d in days]
        data = {"close": px, "adj_close": px, "volume": 1000}
        return pd.DataFrame(data, index=days)  # type: ignore[arg-type]

    def next_earnings(self, ticker: str) -> date | None:
        return None

    def splits(self, ticker: str) -> list[tuple[date, float]]:
        self.splits_calls += 1
        return list(self._splits)


class FakeConsultLLM:
    """reply가 각본 큐에서 Turn을 하나씩 꺼낸다. 받은 situation을 기록해 프롬프트를 검증한다."""

    def __init__(self, turns: Sequence[Turn]):
        self.turns = list(turns)
        self.situations: list[str] = []

    def reply(
        self, situation: str, messages: Sequence[Mapping[str, Any]], side: str = "buy"
    ) -> Turn:
        self.situations.append(situation)
        return self.turns.pop(0)
