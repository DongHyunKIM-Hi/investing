"""이유 태깅 화면·카드·홈 카드 (HTTP). 줄은 실현 손익이 큰 순, 이유는 사용자가 직접 고른다."""

import re
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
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
    assert "그중 손익이 큰 2건만 적어도 <strong>100%</strong>" in html
    assert f'href="{URL}?side=buy"' in html  # 매수만 손익 큰 순으로
    assert "기억 안 남" not in html.split("<form", 1)[0]
    assert "매수만 손익 큰 순으로" not in page(f"{URL}?side=buy")


def test_coverage_line_mentions_trades_saved_as_unknown(
    page, db_client: TestClient, db_session: Session
):
    big = add(db_session, "BIGG", -900.0)
    add(db_session, "WAIT", 100.0)
    db_client.post(f"/trades/{big.id}/tags", data={})  # 아무것도 안 고르고 저장 = 기억 안 남
    html = page()
    assert "비율 <strong>0%</strong>" in html
    assert "'기억 안 남'으로 저장한 1건은 설명한 것으로 치지 않아요" in html
    assert "그중 손익이 큰 1건만 적어도 <strong>10%</strong>" in html


def test_no_coverage_line_before_pnl_is_computed(page, db_session: Session):
    add(db_session, "OLDR", outcome={"status": "closed", "realized_return": 0.1})
    add(db_session, "NONE")
    html = page()
    assert cards(html) == ["NONE", "OLDR"]  # 손익을 모르면 최근 순
    assert "설명하는 비율" not in html and "$" not in html.split("<main", 1)[1]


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
    ],
)
def test_card_entry_hint_for_adds(page, db_session: Session, outcome: dict[str, Any], want: str):
    d = add(db_session, "ADDS", outcome={"status": "open", **outcome})
    assert want in card_of(page(), d)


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
