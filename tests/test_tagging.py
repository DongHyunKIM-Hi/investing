"""이유 태깅 줄 세우기·진행률 (app/services/tagging.py). 위쪽은 순수 함수, 아래쪽은 DB."""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import pytest
from jinja2 import Undefined
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.models import Decision
from app.services.tagging import (
    IMPACT,
    RECENT,
    TOP_N,
    Coverage,
    PnlRow,
    count_untagged,
    coverage,
    has_impact,
    impact_of,
    next_untagged,
    queue_page,
    ranked,
    realized_pnl,
    tag_coverage,
    top_is_first,
)
from app.web import usd
from tests.test_query_count_db import count_selects

DAY = date(2026, 3, 2)


@dataclass(frozen=True)
class Row:
    id: int
    decided_on: date
    outcome: dict[str, Any] | None = None


def row(i: int, pnl: float | None = None, day: date = DAY) -> Row:
    return Row(i, day, None if pnl is None else {"realized_pnl": pnl})


# ---------- 순수 함수 ----------


@pytest.mark.parametrize(
    ("outcome", "want"),
    [
        (None, None),
        ({}, None),  # 재계산 전: 키가 없다
        ({"realized_pnl": None}, None),  # 아직 청산한 게 없다
        ({"realized_pnl": -1240.5}, -1240.5),
        ({"realized_pnl": 300}, 300.0),
        ({"realized_pnl": 0}, 0.0),
        ({"realized_pnl": "12"}, None),
        ({"realized_pnl": True}, None),
        ({"realized_pnl": float("nan")}, None),
    ],
)
def test_realized_pnl_reads_only_real_numbers(outcome: dict[str, Any] | None, want: float | None):
    assert realized_pnl(outcome) == want


def test_impact_is_size_of_pnl_whichever_direction():
    assert impact_of({"realized_pnl": -1240.5}) == 1240.5
    assert impact_of({"realized_pnl": 300}) == 300.0
    assert impact_of({"status": "open"}) == 0.0
    assert impact_of(None) == 0.0


def test_ranked_by_impact_puts_big_wins_and_losses_first():
    rows = [row(1, 50), row(2, -900), row(3), row(4, 400), row(5, -20)]
    assert [r.id for r in ranked(rows)] == [2, 4, 1, 5, 3]


def test_ranked_ties_go_to_most_recent_then_newest_id():
    old, new = date(2025, 1, 2), date(2026, 1, 2)
    rows = [row(1, day=old), row(2, day=new), row(3, day=new), row(4, 100, old), row(5, -100, new)]
    assert [r.id for r in ranked(rows)] == [5, 4, 3, 2, 1]


def test_ranked_recent_ignores_pnl():
    rows = [row(1, -900, date(2025, 1, 2)), row(2, 0, date(2026, 1, 2)), row(3, 5, DAY)]
    assert [r.id for r in ranked(rows, RECENT)] == [3, 2, 1]


def test_ranked_after_continues_behind_a_card_that_left_the_line():
    rows = [row(1, 50), row(2, -900), row(3), row(4, 400), row(5, -20)]
    assert [r.id for r in ranked(rows, IMPACT, after=row(4, 400))] == [1, 5, 3]
    # 4번을 태깅해서 줄에서 빠졌어도 그 자리 뒤부터 이어진다. 앞에 남겨 둔 2번은 다시 안 나온다
    left = [r for r in rows if r.id != 4]
    assert [r.id for r in ranked(left, IMPACT, after=row(4, 400))] == [1, 5, 3]
    assert ranked(rows, IMPACT, after=row(3)) == []
    assert [r.id for r in ranked(rows, RECENT, after=row(3))] == [2, 1]


def test_coverage_counts_money_not_trades():
    rows = [
        PnlRow(-800.0, tagged=True, reasoned=True),
        PnlRow(100.0, tagged=False, reasoned=False),
        PnlRow(-60.0, tagged=False, reasoned=False),
        PnlRow(40.0, tagged=False, reasoned=False),
        PnlRow(None, tagged=False, reasoned=False),  # 손익이 아직 계산되지 않은 행은 뺀다
    ]
    c = coverage(rows, top=2)
    assert (c.n, c.reasoned, c.unknown) == (4, 1, 0)
    assert c.total == pytest.approx(1000.0)
    assert c.explained == pytest.approx(800.0)
    assert c.share == pytest.approx(0.8)
    assert (c.top_n, c.top_add) == (2, pytest.approx(160.0))  # 100 + 60, 40짜리는 3번째
    assert c.share_with_top == pytest.approx(0.96)


def test_coverage_does_not_count_saved_as_unknown_as_explained():
    rows = [
        PnlRow(-500.0, tagged=True, reasoned=False),  # '기억 안 남'으로 저장
        PnlRow(500.0, tagged=True, reasoned=True),
    ]
    c = coverage(rows)
    assert (c.reasoned, c.unknown) == (1, 1)
    assert c.share == pytest.approx(0.5)
    assert (c.top_n, c.top_add) == (0, 0.0)  # 줄에 남은 게 없으면 더 올릴 수도 없다
    assert c.share_with_top == pytest.approx(0.5)


def test_coverage_top_defaults_to_ten_untagged():
    rows = [PnlRow(float(i), tagged=False, reasoned=False) for i in range(1, 13)]
    c = coverage(rows)
    assert c.top_n == TOP_N == 10
    assert c.top_add == pytest.approx(sum(range(3, 13)))
    assert c.share == 0.0


def test_coverage_of_nothing_has_no_share():
    for c in (coverage([]), coverage([PnlRow(0.0, tagged=True, reasoned=True)]), Coverage()):
        assert c.total == 0.0
        assert c.share is None and c.share_with_top is None


def test_has_impact_needs_a_nonzero_realized_pnl():
    assert has_impact([row(1), row(2, -0.01)])
    assert not has_impact([])
    assert not has_impact([row(1), Row(2, DAY, {"status": "open", "mark_return": 0.4})])
    assert not has_impact([row(1, 0.0)])  # 모두 0이면 손익 큰 순이 최근 순과 같다


@dataclass(frozen=True)
class Card:
    side: str
    outcome: dict[str, Any] | None


def closed(pnl: float, side: str = "buy") -> Card:
    return Card(side, {"status": "closed", "realized_pnl": pnl})


def test_top_is_first_only_when_leading_cards_are_the_counted_buys():
    cov = coverage([PnlRow(p, tagged=False, reasoned=False) for p in (-800.0, 300.0, 50.0)], top=2)
    assert (cov.top_n, cov.top_add) == (2, pytest.approx(1100.0))
    buys = [closed(-800.0), closed(300.0), closed(50.0)]
    assert top_is_first(buys, cov)
    # 매도가 사이에 끼면 맨 위 2장을 적어도 그 비율에 못 닿는다
    assert not top_is_first([closed(-900.0, "sell"), *buys], cov)
    assert not top_is_first([buys[0], closed(300.0, "sell"), buys[1]], cov)
    # 일부만 청산한 매수는 줄에는 있어도 진행률에는 없다
    part = Card("buy", {"status": "partial", "realized_pnl": 5000.0})
    assert not top_is_first([part, *buys], cov)
    assert not top_is_first(buys[1:], cov)  # 이어 보는 쪽: 맨 위가 그 몇 건이 아니다
    assert not top_is_first(buys[:1], cov)  # 카드가 모자람
    assert not top_is_first(buys, Coverage())  # 셀 게 없음
    assert not top_is_first([Card("buy", None), Card("buy", {})], cov)


def test_usd_filter_signs_and_rounds():
    assert usd(1234.4) == "+$1,234"
    assert usd(-1240.5) == "-$1,240"
    assert usd(-49399) == "-$49,399"
    assert usd(-1234.5678, 2) == "-$1,234.57"  # 매매 기록·결정 상세가 센트까지 부른다
    assert usd(0) == "$0" and usd(-0.4) == "$0"  # 반올림해 0이면 부호를 붙이지 않는다
    assert usd(None) == "–"
    assert usd(Undefined()) == "–"  # type: ignore[arg-type]  — outcome에 키가 없을 때


# ---------- DB ----------


def add(db: Session, ticker: str, pnl: float | None = None, **over: Any) -> Decision:
    base: dict[str, Any] = {
        "ticker": ticker,
        "side": "buy",
        "source": "csv",
        "decided_on": DAY,
        "reason_tags": [],
        "similar_ids": [],
        "user_action": "executed",
        "outcome": None if pnl is None else {"status": "closed", "realized_pnl": pnl},
    }
    d = Decision(**{**base, **over})
    db.add(d)
    db.flush()
    return d


def tickers(decisions: list[Decision]) -> list[str]:
    return [d.ticker for d in decisions]


def test_queue_orders_by_impact_and_recent(db_session: Session):
    add(db_session, "SMAL", 12.0)
    add(db_session, "LOSS", -5000.0, decided_on=date(2025, 6, 2))
    add(db_session, "OPEN", outcome={"status": "open", "mark_return": 0.4})  # 키가 없는 결정
    add(db_session, "GAIN", 700.0, side="sell")
    page = queue_page(db_session)
    assert tickers(page.cards) == ["LOSS", "GAIN", "SMAL", "OPEN"]
    assert (page.total, page.rest) == (4, 0)
    assert page.tickers == ["GAIN", "LOSS", "OPEN", "SMAL"]
    assert tickers(queue_page(db_session, RECENT).cards) == ["GAIN", "OPEN", "SMAL", "LOSS"]
    assert tickers([d for d in [next_untagged(db_session)] if d]) == ["LOSS"]


def test_queue_says_whether_there_is_any_pnl_to_rank_by(db_session: Session):
    add(db_session, "OPEN", outcome={"status": "open", "mark_return": 0.4})
    add(db_session, "OLDR", outcome={"status": "closed", "realized_return": 0.1})  # 재계산 전
    before = queue_page(db_session)
    assert (before.has_pnl, before.any_pnl) == (False, False)
    add(db_session, "LOSS", -50.0, side="sell")
    assert queue_page(db_session).has_pnl
    only_open = queue_page(db_session, ticker="OPEN")
    assert (only_open.has_pnl, only_open.any_pnl) == (False, True)
    assert not queue_page(db_session, side="buy").has_pnl
    nothing = queue_page(db_session, ticker="NOPE")
    assert (nothing.has_pnl, nothing.any_pnl) == (False, True)


def test_queue_filters_by_side_and_ticker(db_session: Session):
    add(db_session, "AAAA", -300.0)
    add(db_session, "AAAA", 900.0, side="sell")
    add(db_session, "BBBB", 500.0)
    assert tickers(queue_page(db_session, side="buy").cards) == ["BBBB", "AAAA"]
    sells = queue_page(db_session, side="sell")
    assert [(d.ticker, d.side) for d in sells.cards] == [("AAAA", "sell")]
    only = queue_page(db_session, ticker="AAAA")
    assert [d.side for d in only.cards] == ["sell", "buy"]
    assert only.total == 2
    assert only.tickers == ["AAAA", "BBBB"]  # 선택지는 필터와 상관없이 줄 전체에서
    assert queue_page(db_session, ticker="NOPE").cards == []


def test_queue_pages_continue_after_cursor_even_when_it_was_tagged(db_session: Session):
    made = [add(db_session, f"T{i:03d}", float(100 - i)) for i in range(7)]
    first = queue_page(db_session, size=3)
    assert tickers(first.cards) == ["T000", "T001", "T002"]
    assert (first.total, first.rest) == (7, 4)
    for d in first.cards:  # 첫 화면을 모두 태깅 → 줄에서 빠진다
        d.tagged_at = datetime.now(UTC)
    db_session.flush()
    second = queue_page(db_session, after_id=first.cards[-1].id, size=3)
    assert tickers(second.cards) == ["T003", "T004", "T005"]  # 한 건도 건너뛰지 않는다
    assert (second.total, second.rest) == (4, 1)
    assert tickers(queue_page(db_session, after_id=made[-1].id).cards) == []
    assert len(queue_page(db_session, after_id=10**9).cards) == 4  # 없는 id면 처음부터


def test_queue_is_only_my_book_and_finished_consults(db_session: Session):
    add(db_session, "MINE", -10.0)
    add(db_session, "PAPR", -9000.0, context={"origin": "paper"})
    add(db_session, "BOTX", -9000.0, context={"origin": "screen"})
    add(db_session, "TALK", -9000.0, source="consult", verdict=None)  # 아직 상담 중
    add(db_session, "DONE", -20.0, source="consult", verdict="caution")
    add(db_session, "TAGD", -9000.0, tagged_at=datetime.now(UTC), reason_tags=["dip_buy"])
    page = queue_page(db_session)
    assert tickers(page.cards) == ["DONE", "MINE"]
    assert page.tickers == ["DONE", "MINE"]
    assert count_untagged(db_session) == page.total == 2
    assert tickers([d for d in [next_untagged(db_session)] if d]) == ["DONE"]


def test_next_untagged_on_empty_queue(db_session: Session):
    assert next_untagged(db_session) is None
    page = queue_page(db_session, after_id=1)
    assert (page.cards, page.total, page.rest, page.tickers) == ([], 0, 0, [])


def test_tag_coverage_reads_closed_buys_of_my_book(db_session: Session):
    now = datetime.now(UTC)
    add(db_session, "EXPL", -600.0, tagged_at=now, reason_tags=["averaging_down", "unknown"])
    add(db_session, "UNKN", 100.0, tagged_at=now, reason_tags=["unknown"])
    add(db_session, "WAIT", -300.0)
    add(db_session, "PART", outcome={"status": "partial", "realized_pnl": 9000.0})  # 청산 전
    add(db_session, "SELL", 9000.0, side="sell")  # 같은 돈을 두 번 세지 않는다
    add(db_session, "BOTX", 9000.0, context={"origin": "screen"})
    add(db_session, "PAPR", 9000.0, context={"origin": "paper"})
    add(db_session, "OLDR", outcome={"status": "closed", "realized_return": 0.1})  # 재계산 전
    c = tag_coverage(db_session)
    assert (c.n, c.reasoned, c.unknown) == (3, 1, 1)
    assert c.total == pytest.approx(1000.0)
    assert c.share == pytest.approx(0.6)
    assert (c.top_n, c.share_with_top) == (1, pytest.approx(0.9))


def test_tag_coverage_on_empty_db(db_session: Session):
    assert tag_coverage(db_session) == Coverage()


def test_queue_select_count_does_not_grow_with_rows(db_session: Session, db_engine: Engine):
    def selects() -> int:
        db_session.expire_all()
        with count_selects(db_engine) as seen:
            queue_page(db_session)
            next_untagged(db_session)
            tag_coverage(db_session)
        return len(seen)

    for i in range(3):
        add(db_session, f"A{i}", float(i))
    small = selects()
    for i in range(60):
        add(db_session, f"B{i}", float(i))
    assert selects() == small  # 결정마다 따로 읽지 않는다
    assert small <= 4
