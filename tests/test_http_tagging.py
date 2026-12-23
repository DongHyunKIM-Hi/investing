"""이유 태깅 화면·카드·홈 카드 (HTTP). 줄은 실현 손익이 큰 순, 이유는 사용자가 직접 고른다."""

import re
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.models import Decision, Fill
from tests.conftest import login
from tests.test_query_count_db import count_selects

DAY = date(2026, 3, 2)
URL = "/trades/tagging"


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


def cards(html: str) -> list[str]:
    """화면에 나온 카드의 종목, 위에서부터."""
    return re.findall(r'<a href="/trades/\d+">[\d-]+ · (\w+) · ', html)


def card_of(html: str, d: Decision) -> str:
    start = html.index(f'<article id="decision-{d.id}">')
    return html[start : html.index("</article>", start)]


def head_of(html: str, d: Decision) -> str:
    """카드에서 폼 앞부분 (폼의 이유 목록에도 '물타기' 같은 낱말이 있어서)."""
    return card_of(html, d).split("<form", 1)[0]


def body(html: str) -> str:
    return html.split("<main", 1)[1]


@pytest.fixture
def page(db_client: TestClient):
    login(db_client)

    def get(url: str = URL) -> str:
        resp = db_client.get(url)
        assert resp.status_code == 200, resp.text[:300]
        return resp.text

    return get


# ---------- 줄 순서·필터·넘기기 ----------


def test_default_order_is_biggest_pnl_first(page, db_session: Session):
    add(db_session, "SMAL", 12.0)
    add(db_session, "LOSS", -5000.0, decided_on=date(2025, 6, 2))
    add(db_session, "OPEN", outcome={"status": "open", "mark_return": 0.4})
    add(db_session, "GAIN", 700.0, side="sell")
    assert cards(page()) == ["LOSS", "GAIN", "SMAL", "OPEN"]
    assert cards(page(f"{URL}?order=recent")) == ["GAIN", "OPEN", "SMAL", "LOSS"]
    html = page()
    assert "이유가 비어 있는 결정 4건" in html
    assert f'href="{URL}?order=recent"' in html and f'href="{URL}"' in html


def test_filters_by_side_and_ticker(page, db_session: Session):
    add(db_session, "AAAA", -300.0)
    add(db_session, "AAAA", 900.0, side="sell")
    add(db_session, "BBBB", 500.0)
    assert cards(page(f"{URL}?side=buy")) == ["BBBB", "AAAA"]
    sells = page(f"{URL}?side=sell")
    assert cards(sells) == ["AAAA"] and "그때 왜 팔았을까?" in sells
    html = page(f"{URL}?ticker=aaaa")  # 소문자로 적어도 같은 종목
    assert cards(html) == ["AAAA", "AAAA"]
    assert '<option value="AAAA" selected>' in html and '<option value="BBBB" >' in html
    assert "지우기" in html
    empty = page(f"{URL}?ticker=NOPE&side=sell")
    assert cards(empty) == [] and "필터 지우기" in empty


def test_next_link_keeps_filters_and_continues_after_last_card(
    page, db_client: TestClient, db_session: Session
):
    buys = [add(db_session, f"B{i:02d}", float(1000 - i)) for i in range(33)]
    add(db_session, "SELL", 99999.0, side="sell")
    first = page(f"{URL}?side=buy&order=zzz")
    assert cards(first) == [d.ticker for d in buys[:30]]
    link = f"{URL}?side=buy&amp;after={buys[29].id}"
    assert f'href="{link}"' in first and "다음 3건" in first and "이 뒤로 3건" in first
    # 첫 화면을 저장하고 넘어가도 한 건도 건너뛰지 않는다
    for d in buys[:30]:
        saved = db_client.post(f"/trades/{d.id}/tags", data={"reasons": "dip_buy"})
        assert saved.status_code == 200
    rest = page(link.replace("&amp;", "&"))
    assert cards(rest) == ["B30", "B31", "B32"]
    assert "다음" not in rest and f'href="{URL}?side=buy"' in rest and "처음부터" in rest


def test_next_link_says_thirty_and_keeps_order(page, db_session: Session):
    made = [add(db_session, f"C{i:02d}", decided_on=date(2026, 1, 1 + i % 28)) for i in range(65)]
    html = page(f"{URL}?order=recent&ticker=")
    assert len(cards(html)) == 30 and "다음 30건" in html
    last = re.search(r"after=(\d+)", html)
    assert last and f'href="{URL}?order=recent&amp;after={last.group(1)}"' in html
    assert int(last.group(1)) in {d.id for d in made}


@pytest.mark.parametrize(
    "query",
    [
        "order=nope&side=both",
        "after=abc",
        "after=-3",
        "after=99999999999999999999999999",
        "after=²",
        "after=123456789",  # 없는 결정
        "ticker=%3Cscript%3E&side=",
        "page=7",
    ],
)
def test_unknown_query_values_fall_back(page, db_session: Session, query: str):
    add(db_session, "AAAA", -300.0)
    html = page(f"{URL}?{query}")
    assert "<script>" not in html.split("<main", 1)[1]
    if "ticker" not in query:
        assert cards(html) == ["AAAA"]


def test_other_books_and_unfinished_consults_never_show(page, db_session: Session):
    add(db_session, "MINE", -10.0)
    add(db_session, "PAPR", -9000.0, context={"origin": "paper"})
    add(db_session, "BOTX", -9000.0, context={"origin": "screen"})
    add(db_session, "TALK", -9000.0, source="consult", verdict=None)
    html = page()
    assert cards(html) == ["MINE"]
    for other in ("PAPR", "BOTX", "TALK"):
        assert other not in html


def test_page_select_count_does_not_grow_with_rows(page, db_session: Session, db_engine: Engine):
    def selects() -> int:
        db_session.expire_all()
        with count_selects(db_engine) as seen:
            page()
        return len(seen)

    for i in range(3):
        add(db_session, f"A{i}", float(i))
    small = selects()
    for i in range(50):
        add(db_session, f"B{i}", float(i))
    assert selects() == small
    assert small <= 3


# ---------- 진행률 한 줄 ----------


def test_coverage_line_shows_explained_share_and_top_untagged(page, db_session: Session):
    now = datetime.now(UTC)
    add(db_session, "EXPL", -600.0, tagged_at=now, reason_tags=["averaging_down"])
    add(db_session, "WAIT", -300.0)
    add(db_session, "TINY", 100.0)
    html = page()
    assert "청산한 매수 3건의 손익 중 이유가 적힌 매매가 설명하는 비율 <strong>60%</strong>" in html
    # 맨 위 두 장이 바로 그 매수라서 "위에서부터"라고 말할 수 있다
    assert cards(html) == ["WAIT", "TINY"]
    assert "위에서부터 2건만 적어도 <strong>100%</strong>" in html
    assert "매수만 손익 큰 순으로" not in html
    assert "기억 안 남" not in html.split("<form", 1)[0]
    assert "비율은 화면을 새로 열 때 다시 계산돼요" in html


def test_coverage_promise_is_tied_to_the_view_that_delivers_it(page, db_session: Session):
    add(db_session, "SOLD", -900.0, side="sell")  # 매도가 줄 맨 위에 선다 — 비율에는 안 들어간다
    add(db_session, "WAIT", -300.0)
    add(db_session, "TINY", 100.0)
    mixed = page()
    assert cards(mixed) == ["SOLD", "WAIT", "TINY"]
    promise = "아직 이유가 비어 있는 매수 중 손익이 큰 2건만 적어도 <strong>100%</strong>"
    assert promise in mixed
    assert "위에서부터" not in body(mixed) and "그중" not in body(mixed)
    assert f'<a href="{URL}?side=buy">매수만 손익 큰 순으로 보기</a>' in mixed
    assert "매수 기준이라 매도에 적은 이유는 이 비율에 들어가지 않아요" in mixed
    buys = page(f"{URL}?side=buy")
    assert cards(buys) == ["WAIT", "TINY"]
    assert "위에서부터 2건만 적어도 <strong>100%</strong>" in buys
    assert "매수만 손익 큰 순으로" not in buys and "매도에 적은 이유" not in buys
    # 최근 순으로 보면 맨 위 두 장이 그 매수라는 보장이 없다
    recent = page(f"{URL}?side=buy&order=recent")
    assert promise in recent and "위에서부터" not in body(recent)
    assert "매수만 손익 큰 순으로 보기" in recent


def test_coverage_promise_on_a_later_page_points_back(page, db_session: Session):
    buys = [add(db_session, f"B{i:02d}", float(1000 - i)) for i in range(33)]
    first = page(f"{URL}?side=buy")
    assert "위에서부터 10건만 적어도" in first
    later = page(f"{URL}?side=buy&after={buys[29].id}")
    assert cards(later) == ["B30", "B31", "B32"]
    assert "아직 이유가 비어 있는 매수 중 손익이 큰 10건만 적어도" in later
    assert "위에서부터" not in body(later)


def test_coverage_line_mentions_trades_saved_as_unknown(
    page, db_client: TestClient, db_session: Session
):
    big = add(db_session, "BIGG", -900.0)
    add(db_session, "WAIT", 100.0)
    db_client.post(f"/trades/{big.id}/tags", data={})  # 아무것도 안 고르고 저장 = 기억 안 남
    html = page()
    assert "비율 <strong>0%</strong>" in html
    assert "'기억 안 남'이거나 이유 없이 저장한 1건은 설명한 것으로 치지 않아요" in html
    assert "위에서부터 1건만 적어도 <strong>10%</strong>" in html
    # 어휘에 없는 값만 보내면 이유가 빈 채로 저장된다 — 그것도 같은 문장에 들어간다
    wait = db_session.scalars(select(Decision).where(Decision.ticker == "WAIT")).one()
    db_client.post(f"/trades/{wait.id}/tags", data={"reasons": "nope"})
    assert wait.reason_tags == []
    html = page()
    assert "'기억 안 남'이거나 이유 없이 저장한 2건은 설명한 것으로 치지 않아요" in html
    assert "건만 적어도" not in html  # 줄에 남은 매수가 없다


def test_no_coverage_line_before_pnl_is_computed(page, db_session: Session):
    add(db_session, "OLDR", outcome={"status": "closed", "realized_return": 0.1})
    add(db_session, "NONE")
    html = page()
    assert cards(html) == ["NONE", "OLDR"]  # 손익을 모르면 최근 순
    assert "설명하는 비율" not in html and "$" not in body(html)
    # 그러니 '손익 큰 순'이라고 말하지 않는다 (재계산 전의 실제 화면)
    assert "손익 큰 순" not in body(html) and "큰 매매부터" not in body(html)
    assert "이유가 비어 있는 결정 2건 · 최근 순 — 아직 실현 손익이 적힌 매매가 없어요" in html
    assert "'시세·결과 재계산' 때 계산돼요" in html
    assert cards(page(f"{URL}?order=recent")) == ["NONE", "OLDR"]
    assert "손익 큰 순" not in body(page(f"{URL}?order=recent"))


def test_order_buttons_only_where_there_is_pnl_to_rank_by(page, db_session: Session):
    add(db_session, "LOSS", -500.0)
    add(db_session, "HELD", outcome={"status": "open", "mark_return": 0.1})
    add(db_session, "HELD", outcome={"status": "open", "mark_return": 0.2})
    both = page()
    assert 'aria-current="page">손익 큰 순</a>' in both
    assert "실현 손익(번 돈·잃은 돈)이 큰 매매부터" in both
    recent = page(f"{URL}?order=recent")
    assert 'aria-current="page">최근 순</a>' in recent and "큰 매매부터" not in recent
    # 보유 중인 종목만 고르면 줄 세울 손익이 없다: 최근 순이라고 말하고, 재계산 탓으로 돌리지 않는다
    held = page(f"{URL}?ticker=HELD")
    assert ">손익 큰 순</a>" not in held and "큰 매매부터" not in held
    assert "이유가 비어 있는 결정 2건 · 최근 순 — 여기에는 실현 손익이 적힌 매매가 없어요" in held
    assert "재계산" not in body(held)
    assert "지우기" in held


def test_empty_queue_says_done(page):
    html = page()
    assert "태깅할 결정이 없습니다" in html and "설명하는 비율" not in html
    assert "손익 큰 순" not in html and "다음" not in html


# ---------- 카드의 기억 단서 ----------


def test_card_shows_dollars_holding_and_close_date(page, db_session: Session):
    d = add(
        db_session,
        "LOSS",
        outcome={
            "status": "closed",
            "realized_return": -0.032,
            "realized_pnl": -1240.4,
            "holding_days": 12,
            "closed_on": "2026-03-14",
        },
    )
    card = card_of(page(), d)
    assert '<span class="down">-3.2% (-$1,240)</span>' in card
    assert "12일 보유 · 03-14 청산" in card
    assert "물타기" not in card.split("<form", 1)[0] and "불타기" not in card


def test_card_close_date_keeps_year_when_it_differs(page, db_session: Session):
    long = add(
        db_session,
        "LONG",
        decided_on=date(2025, 11, 3),
        outcome={
            "status": "closed",
            "realized_return": 0.2,
            "realized_pnl": 300.0,
            "holding_days": 120,
            "closed_on": "2026-03-03",
        },
    )
    day = add(
        db_session,
        "DAYT",
        outcome={
            "status": "closed",
            "realized_return": 0.01,
            "realized_pnl": 0.4,
            "holding_days": 0,
            "closed_on": DAY.isoformat(),
        },
    )
    html = page()
    assert "120일 보유 · 2026-03-03 청산" in card_of(html, long)
    assert '<span class="up">+20.0% (+$300)</span>' in card_of(html, long)
    assert "당일 청산" in card_of(html, day) and "0일" not in card_of(html, day)
    assert '<span class="up">+1.0% ($0)</span>' in card_of(html, day)  # 1달러 미만: 부호 없이


def test_card_closed_buy_shows_only_the_facts_it_has(page, db_session: Session):
    base = {"status": "closed", "realized_return": -0.05, "realized_pnl": -50.0}
    bare = add(db_session, "BARE", outcome=base)
    days = add(db_session, "DAYS", outcome={**base, "holding_days": 12})
    date_only = add(db_session, "DATE", outcome={**base, "closed_on": "2026-03-14"})
    html = page()
    assert '<span class="down">-5.0% (-$50)</span>' in head_of(html, bare)
    assert "<small" not in head_of(html, bare) and "·" not in head_of(html, bare).split("→")[1]
    assert '<small class="muted">· 12일 보유</small>' in head_of(html, days)
    assert '<small class="muted">· 03-14 청산</small>' in head_of(html, date_only)


def test_card_shows_no_dollars_next_to_an_unrealized_return(page, db_session: Session):
    # 평가 수익률 옆에 실현 손익을 붙이면 서로 다른 것을 한 숫자처럼 읽게 된다
    d = add(
        db_session,
        "MARK",
        outcome={"status": "open", "mark_return": 0.3, "realized_pnl": 55.0, "holding_days": 9},
    )
    head = head_of(page(), d)
    assert '<span class="up">+30.0%</span>' in head and "$" not in head


def test_card_for_open_and_partial_buys(page, db_session: Session):
    held = add(
        db_session,
        "HELD",
        outcome={"status": "open", "mark_return": -0.21, "holding_days": 40, "realized_pnl": None},
    )
    part = add(
        db_session,
        "PART",
        outcome={
            "status": "partial",
            "realized_return": 0.05,
            "realized_pnl": 55.0,
            "mark_return": 0.3,
            "holding_days": 9,
        },
    )
    html = page()
    assert '<span class="down">-21.0%</span>' in card_of(html, held)
    assert "보유 중 · 40일째" in card_of(html, held) and "$" not in card_of(html, held)
    assert '<span class="up">+5.0% (+$55)</span>' in card_of(html, part)
    assert "일부 청산 · 보유 중 · 9일째" in card_of(html, part)


@pytest.mark.parametrize(
    ("outcome", "want"),
    [
        (
            {"entry_kind": "add_down", "prior_return": -0.12},
            "물타기였어요 — 들고 있던 평단보다 12% 아래에서 더 샀어요",
        ),
        (
            {"entry_kind": "add_up", "prior_return": 0.304},
            "불타기였어요 — 들고 있던 평단보다 30% 위에서 더 샀어요",
        ),
        ({"entry_kind": "add_down"}, "물타기였어요 — 들고 있던 평단보다 아래에서 더 샀어요"),
        (
            {"entry_kind": "add_up", "prior_return": 0.001},
            "불타기였어요 — 들고 있던 평단보다 위에서 더 샀어요",
        ),
        # 반올림해서 0%면 숫자를 빼고 방향만
        (
            {"entry_kind": "add_down", "prior_return": -0.005},
            "물타기였어요 — 들고 있던 평단보다 아래에서 더 샀어요",
        ),
        (
            {"entry_kind": "add_down", "prior_return": -0.0149},
            "물타기였어요 — 들고 있던 평단보다 1% 아래에서 더 샀어요",
        ),
        # 구분과 숫자의 방향이 어긋나면 숫자는 쓰지 않는다
        (
            {"entry_kind": "add_down", "prior_return": 0.12},
            "물타기였어요 — 들고 있던 평단보다 아래에서 더 샀어요",
        ),
        # 평단과 똑같은 값이면 위도 아래도 아니다
        ({"entry_kind": "add_up", "prior_return": 0.0}, "들고 있던 평단과 같은 값에 더 샀어요"),
        ({"entry_kind": "add_down", "prior_return": 0}, "들고 있던 평단과 같은 값에 더 샀어요"),
    ],
)
def test_card_entry_hint_for_adds(page, db_session: Session, outcome: dict[str, Any], want: str):
    d = add(db_session, "ADDS", outcome={"status": "open", **outcome})
    head = head_of(page(), d)
    assert f'<p class="ctx muted">{want}</p>' in head
    assert " 0%" not in head
    if outcome.get("prior_return") == 0:
        assert "타기" not in head and "위에서" not in head and "아래에서" not in head


def test_card_has_no_entry_hint_for_new_positions_or_sells(page, db_session: Session):
    new = add(db_session, "NEWP", outcome={"status": "open", "entry_kind": "new"})
    sell = add(
        db_session,
        "SOLD",
        side="sell",
        outcome={
            "realized_return": 0.1,
            "realized_pnl": 410.0,
            "holding_days": 30,
            "entry_kind": "add_down",
        },
    )
    quick = add(db_session, "QUIK", side="sell", outcome={"holding_days": 0})
    html = page()
    for d in (new, sell, quick):
        assert "였어요" not in card_of(html, d)
    assert '<span class="up">+10.0% (+$410)</span>' in card_of(html, sell)
    assert "30일 보유 뒤 매도" in card_of(html, sell)
    assert "산 날 바로 매도" in card_of(html, quick)


def test_card_without_outcome_shows_only_the_form(page, db_session: Session):
    bare = add(db_session, "BARE")
    empty = add(db_session, "EMPT", outcome={})
    html = page()
    for d in (bare, empty):
        head = card_of(html, d).split("<form", 1)[0]
        assert "→" not in head and "보유" not in head and "$" not in head
        assert f'hx-post="/trades/{d.id}/tags"' in card_of(html, d)


def test_card_survives_odd_outcome_values(page, db_session: Session):
    odd = {
        "status": "closed",
        "realized_return": -0.5,
        "realized_pnl": "many",
        "holding_days": "long",
        "closed_on": 20260314,
        "entry_kind": "add_down",
        "prior_return": "low",
    }
    d = add(db_session, "ODDV", outcome=odd)
    head = card_of(page(), d).split("<form", 1)[0]
    assert '<span class="down">-50.0%</span>' in head and "$" not in head
    assert "물타기였어요 — 들고 있던 평단보다 아래에서 더 샀어요" in head
    assert "일 보유" not in head and "청산" not in head


def test_card_form_never_prefills_reasons_and_escapes_memo(page, db_session: Session):
    d = add(
        db_session,
        "MEMO",
        reason_text='"><script>alert(1)</script>',
        outcome={"status": "open", "entry_kind": "add_down", "prior_return": -0.2},
    )
    card = card_of(page(), d)
    assert "<script>" not in card and "&lt;script&gt;" in card
    # 물타기였다는 사실은 보여 주되, 이유 칸의 '물타기'를 대신 골라 두지는 않는다
    assert re.search(r'name="reasons" value="\w+" checked', card) is None
    assert 'name="reasons" value="averaging_down" >' in card
    assert f'hx-target="#decision-{d.id}" hx-swap="outerHTML"' in card


# ---------- 저장·홈 카드 ----------


def with_fill(db: Session, d: Decision) -> None:
    """홈은 체결이 하나라도 있어야 '처음이시죠' 안내 대신 태깅 카드를 보여 준다."""
    db.add(
        Fill(
            decision=d,
            ticker=d.ticker,
            side=d.side,
            trade_date=d.decided_on,
            price=Decimal("10"),
            quantity=Decimal(1),
            dedup_key=f"tag-{d.id}",
        )
    )
    db.flush()


def test_save_keeps_response_shape_outside_queue(db_client: TestClient, db_session: Session):
    login(db_client)
    d = add(db_session, "SAVE", -50.0)
    resp = db_client.post(
        f"/trades/{d.id}/tags",
        data={"reasons": ["dip_buy", "nope"], "emotion": "fomo", "reason_text": " 급락 "},
    )
    assert resp.status_code == 200
    assert f'<article id="decision-{d.id}">' in resp.text and "저장됨" in resp.text
    assert "저가 매수" in resp.text and "tag-queue" not in resp.text
    assert (d.reason_tags, d.emotion, d.reason_text) == (["dip_buy"], "fomo", "급락")
    assert d.tagged_at is not None


def test_home_card_follows_impact_order_and_shows_progress(
    db_client: TestClient, db_session: Session
):
    login(db_client)
    small = [add(db_session, f"S{i}", float(i + 1)) for i in range(4)]
    big = add(db_session, "BIGL", -880.0, decided_on=date(2024, 5, 6))
    mid = add(db_session, "MIDG", 110.0)
    with_fill(db_session, small[0])
    home = db_client.get("/consult").text
    assert "이유가 비어 있는 과거 결정 6건" in home and "실현 손익이 큰 매매부터" in home
    assert cards(home) == ["BIGL"]
    assert "미태깅 결정 6건 · 청산한 매수 손익의 0%에 이유가 적혔어요" in home
    assert f'hx-post="/trades/{big.id}/tags?queue=1" hx-target="#tag-queue"' in home

    saved = db_client.post(f"/trades/{big.id}/tags?queue=1", data={"reasons": "averaging_down"})
    assert saved.status_code == 200
    assert "저장됨" in saved.text and cards(saved.text) == ["MIDG"]  # 다음으로 큰 것
    assert "남은 미태깅 결정 5건 · 청산한 매수 손익의 88%에 이유가 적혔어요" in saved.text
    assert f'hx-post="/trades/{mid.id}/tags?queue=1"' in saved.text


def test_home_card_without_pnl_shows_latest_and_no_progress(
    db_client: TestClient, db_session: Session
):
    login(db_client)
    made = [add(db_session, f"N{i}", decided_on=date(2026, 1, 5 + i)) for i in range(5)]
    with_fill(db_session, made[0])
    home = db_client.get("/consult").text
    assert cards(home) == ["N4"]
    assert "미태깅 결정 5건 · <a" in home and "이유가 적혔어요" not in home
    # 줄 세울 손익이 없으면 '손익이 큰 매매부터'라고 하지 않는다
    assert "이유가 비어 있는 과거 결정 5건" in home and "손익이 큰 매매부터" not in home


def test_home_progress_line_says_what_does_not_count(db_client: TestClient, db_session: Session):
    login(db_client)
    sold = add(db_session, "SOLD", -900.0, side="sell")
    big = add(db_session, "BIGB", -500.0)
    small = [add(db_session, f"S{i}", float(i + 1)) for i in range(4)]
    add(db_session, "SEL2", 3.5, side="sell")
    with_fill(db_session, big)
    line = "청산한 매수 손익의 {}%에 이유가 적혔어요"
    blank_saved = "'기억 안 남'이거나 이유 없이 저장한 1건은 이 비율에 들어가지 않아요"
    no_sell = "(매도에 적은 이유는 이 비율에 들어가지 않아요)"
    no_blank = f"({blank_saved})"
    both = f"(매도에 적은 이유와 {blank_saved})"

    home = db_client.get("/consult").text
    assert cards(home) == ["SOLD"]  # 가장 큰 손익이 매도 쪽에 있다
    assert f"{line.format(0)} {no_sell}" in home
    # 매도에 이유를 적어도 비율은 그대로다 — 왜 그런지 계속 말해 준다
    saved = db_client.post(f"/trades/{sold.id}/tags?queue=1", data={"reasons": "stop_loss"}).text
    assert cards(saved) == ["BIGB"]
    assert f"{line.format(0)} {no_sell}" in saved
    # '모르면 그냥 저장'을 따랐을 때도 마찬가지
    blank = db_client.post(f"/trades/{big.id}/tags?queue=1", data={}).text
    assert cards(blank) == ["S3"]
    assert f"{line.format(0)} {no_blank}" in blank and "매도에 적은" not in blank
    done = db_client.post(f"/trades/{small[3].id}/tags?queue=1", data={"reasons": "dip_buy"}).text
    assert cards(done) == ["SEL2"]
    assert f"{line.format(1)} {both}" in done  # 4 / 510


def test_home_progress_line_is_plain_when_everything_counts(
    db_client: TestClient, db_session: Session
):
    login(db_client)
    made = [add(db_session, f"S{i}", float(i + 1)) for i in range(5)]
    with_fill(db_session, made[0])
    home = db_client.get("/consult").text
    assert "청산한 매수 손익의 0%에 이유가 적혔어요 · <a" in home
    assert "들어가지 않아요" not in home


def test_home_has_no_card_below_nudge_threshold(db_client: TestClient, db_session: Session):
    login(db_client)
    d = add(db_session, "FEWW", -500.0)
    with_fill(db_session, d)
    home = db_client.get("/consult").text
    assert cards(home) == [] and "이유가 비어 있는 과거 결정이 1건 있어요" in home


def test_queue_save_on_last_card_says_all_done(db_client: TestClient, db_session: Session):
    login(db_client)
    d = add(db_session, "LAST", -50.0)
    resp = db_client.post(f"/trades/{d.id}/tags?queue=1", data={"reasons": "news"})
    assert resp.status_code == 200
    assert "모두 채웠어요" in resp.text and cards(resp.text) == []
