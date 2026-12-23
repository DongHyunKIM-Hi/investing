"""장부 분리 — 내 거래와 스크리너 봇의 가상 거래가 어디에서도 섞이지 않는다 (app/books.py)."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.books import MINE, PAPER, SCREEN, as_book, book_of
from app.config import settings
from app.mcp_server import _positions, _scorecard
from app.models import Decision, Fill, LotMatch
from app.services.consult import (
    held_tickers,
    holding_of,
    judge,
    open_consult,
    resume_consult,
    start_consult,
)
from app.services.engine.backtest import backtest
from app.services.engine.case import Case
from app.services.engine.similarity import find_similar
from app.services.engine.verdict import patterns
from app.services.holdings import watches
from app.services.importer.csv_parser import ParsedFill
from app.services.importer.pipeline import import_fills
from app.services.market.prices import PriceService
from app.services.recompute import recompute_tickers
from app.services.tagging import count_untagged
from app.services.weekly import weekly_review
from tests.conftest import login
from tests.fakes import FakeProvider

TODAY = date.today()
BOT = {"origin": "screen"}


def svc(db: Session) -> PriceService:
    return PriceService(db, provider=FakeProvider())


def ago(days: int) -> date:
    return TODAY - timedelta(days=days)


def add(
    db: Session, book: str, day: date, side: str = "buy", ticker: str = "ZZZT", **over: Any
) -> Decision:
    base: dict[str, Any] = {
        "ticker": ticker,
        "side": side,
        "source": "consult" if book == SCREEN else "csv",
        "decided_on": day,
        "reason_tags": ["dip_buy"] if side == "buy" else ["target_hit"],
        "similar_ids": [],
        "user_action": "executed",
        "context": dict(BOT) if book == SCREEN else {},
    }
    d = Decision(**(base | over))
    db.add(d)
    db.flush()
    return d


def fill(db: Session, d: Decision, price: int, key: str, qty: int = 10) -> Fill:
    f = Fill(
        decision=d,
        ticker=d.ticker,
        side=d.side,
        trade_date=d.decided_on,
        price=Decimal(price),
        quantity=Decimal(qty),
        fee=Decimal(0),
        dedup_key=key,
    )
    db.add(f)
    db.flush()
    return f


def closed(win: bool, day: date) -> dict[str, Any]:
    ret = 0.1 if win else -0.1
    return {"status": "closed", "closed_on": day.isoformat(), "win": win, "realized_return": ret}


# ── 표시 ──


@pytest.mark.parametrize(
    ("ctx", "expected"),
    [
        (None, MINE),
        ({}, MINE),
        ({"origin": None}, MINE),
        ({"origin": "x"}, MINE),
        (BOT, SCREEN),
        ({"origin": "paper"}, PAPER),
    ],
)
def test_book_is_the_same_in_python_and_sql(db_session: Session, ctx: Any, expected: str):
    d = add(db_session, MINE, TODAY, context=ctx)
    assert book_of(ctx) == d.book == expected
    assert db_session.scalars(select(Decision.id).where(Decision.book == expected)).all() == [d.id]
    other = SCREEN if expected == MINE else MINE
    assert db_session.scalars(select(Decision.id).where(Decision.book == other)).all() == []


def test_unknown_book_in_url_is_mine():
    assert [as_book(b) for b in ("screen", "mine", "", "x")] == [SCREEN, MINE, MINE, MINE]


# ── 엔진 ──


def _case(id: int, book: str, days_ago: int, win: bool = True) -> Case:
    ctx = {"rsi14": 30.0, "ret_20d": -0.2} | (BOT if book == SCREEN else {})
    return Case(
        id=id,
        ticker="ZZZT",
        decided_on=ago(days_ago),
        tags=frozenset({"dip_buy"}),
        context=ctx,
        closed_on=ago(days_ago - 5),
        win=win,
        ret=0.1 if win else -0.1,
    )


@pytest.mark.parametrize("book", [MINE, SCREEN])
def test_engine_compares_only_within_a_book(book: str):
    other = SCREEN if book == MINE else MINE
    same = [_case(i, book, 100 + i) for i in range(1, 5)]
    history = same + [_case(i, other, 100 + i, win=False) for i in range(11, 31)]
    query = _case(99, book, 0)
    assert {m.case.id for m in find_similar(query, history)} == {1, 2, 3, 4}
    assert {p.stats.n for p in patterns(query, history)} == {4}
    # 백테스트도 같은 규칙이라 상대 장부가 있든 없든 점수가 같다
    mixed = [r.verdict for r in backtest(history) if r.case.book == book]
    assert mixed == [r.verdict for r in backtest(same)]


def test_bot_wins_do_not_become_my_win_rate(db_session: Session):
    for i in range(6):
        add(db_session, SCREEN, ago(60 + i), outcome=closed(True, ago(40 + i)))
    mine = start_consult(db_session, "ZZZT", svc(db_session))
    mine.reason_tags = ["dip_buy"]
    judge(db_session, mine)
    assert mine.verdict == "insufficient" and mine.similar_ids == []
    assert (mine.verdict_detail or {})["history_size"] == 0

    bot = start_consult(db_session, "ZZZT", svc(db_session), book=SCREEN)
    bot.reason_tags = ["dip_buy"]
    judge(db_session, bot)
    assert (bot.verdict_detail or {})["history_size"] == 6 and len(bot.similar_ids) == 6


# ── FIFO·보유 ──


def test_my_sale_never_closes_a_bot_lot(db_session: Session):
    """봇이 먼저 싸게 산 lot이 있어도 내 매도는 내가 산 것하고만 짝지어진다."""
    bot = add(db_session, SCREEN, ago(30))
    bot_fill = fill(db_session, bot, 50, "manual:bot")
    buy = add(db_session, MINE, ago(20))
    buy_fill = fill(db_session, buy, 100, "b")
    sell = add(db_session, MINE, ago(10), side="sell")
    sell_fill = fill(db_session, sell, 110, "s")
    assert recompute_tickers(db_session, ["ZZZT"], svc(db_session)) == []

    pairs = db_session.scalars(select(LotMatch)).all()
    assert [(m.buy_fill_id, m.sell_fill_id) for m in pairs] == [(buy_fill.id, sell_fill.id)]
    assert (buy.outcome or {})["realized_return"] == pytest.approx(0.10)
    assert (bot.outcome or {})["status"] == "open"

    prices = svc(db_session)
    assert watches(db_session, prices, TODAY) == [] and held_tickers(db_session) == []
    (w,) = watches(db_session, prices, TODAY, SCREEN)
    assert (w.ticker, w.quantity, w.avg_cost) == ("ZZZT", 10, 50)
    assert holding_of(db_session, "ZZZT", None, TODAY, []) == {}
    assert bot_fill.book == SCREEN and buy_fill.book == MINE


def test_fill_without_a_decision_is_mine(db_session: Session):
    f = Fill(
        ticker="ZZZT", side="buy", trade_date=ago(5), price=Decimal(10), quantity=Decimal(1),
        dedup_key="orphan",
    )  # fmt: skip
    db_session.add(f)
    db_session.flush()
    assert f.book == MINE and held_tickers(db_session) == [("ZZZT", 1.0)]


# ── 상담 이어가기 ──


def test_open_consults_are_separate_and_resume_keeps_the_book(db_session: Session):
    prices = svc(db_session)
    bot = start_consult(db_session, "ZZZT", prices, book=SCREEN)
    assert open_consult(db_session, "ZZZT", "buy") is None
    assert open_consult(db_session, "ZZZT", "buy", SCREEN) is bot
    resume_consult(bot, {"rsi14": 40.0}, TODAY)
    assert bot.book == SCREEN
    mine = start_consult(db_session, "ZZZT", prices)
    resume_consult(mine, {"rsi14": 40.0}, TODAY)
    assert mine.book == MINE


# ── 증권사 체결 가져오기 ──


@pytest.mark.parametrize("gap", [0, 1])
def test_import_never_touches_bot_trades(db_session: Session, gap: int):
    """봇이 같은 날(또는 전날) 같은 종목을 샀어도 실제 체결은 새 결정이 되고 봇 체결은 남는다."""
    bot = add(db_session, SCREEN, ago(10 + gap), verdict="recommend")
    fill(db_session, bot, 50, "manual:bot")
    parsed = ParsedFill("ZZZT", "buy", ago(10), 0, Decimal(100), Decimal(3), Decimal(0), "real")
    summary = import_fills(db_session, [parsed])
    assert (summary.new_decisions, summary.linked_decisions, summary.replaced_manual) == (1, 0, 0)
    real = db_session.scalars(select(Fill).where(Fill.dedup_key == "real")).one()
    assert real.decision_id != bot.id and real.book == MINE
    assert [f.dedup_key for f in bot.fills] == ["manual:bot"]


# ── 화면·API·MCP ──


@pytest.fixture
def both(db_session: Session) -> Session:
    bot = add(
        db_session, SCREEN, ago(5), ticker="BOTX", verdict="recommend", win_prob=0.6,
        outcome={"status": "open", "mark_return": 0.01},
    )  # fmt: skip
    fill(db_session, bot, 50, "manual:bot")
    me = add(db_session, MINE, ago(5), ticker="MEEX", outcome={"status": "open"})
    fill(db_session, me, 100, "real")
    return db_session


@pytest.mark.parametrize("path", ["/trades", "/positions"])
def test_lists_show_one_book_at_a_time(db_client: TestClient, both: Session, path: str):
    login(db_client)
    mine, bot = db_client.get(path).text, db_client.get(f"{path}?book=screen").text
    assert "MEEX" in mine and "BOTX" not in mine
    assert "BOTX" in bot and "MEEX" not in bot
    assert f'href="{path}?book=screen"' in mine and f'href="{path}"' in bot
    assert "이유가 비어 있는 결정" not in bot  # 내 할 일을 봇 화면에 띄우지 않는다


@pytest.mark.parametrize("path", ["/report", "/backtest"])
def test_summaries_can_switch_books(db_client: TestClient, both: Session, path: str):
    login(db_client)
    for url in (path, f"{path}?book=screen", f"{path}?book=nope"):
        page = db_client.get(url)
        assert page.status_code == 200 and f'href="{path}?book=screen"' in page.text
    assert "BOTX" not in db_client.get(path).text


def test_home_and_weekly_review_are_about_me(db_client: TestClient, both: Session):
    login(db_client)
    assert "BOTX" not in db_client.get("/consult").text
    review = weekly_review(both, svc(both), TODAY)
    assert review.consults == []
    assert count_untagged(both) == 1  # 내 CSV 결정만. 봇 결정은 태깅할 이유가 없다


def test_no_tabs_without_bot_trades(db_client: TestClient, db_session: Session):
    add(db_session, MINE, ago(5), ticker="MEEX")
    login(db_client)
    for path in ("/trades", "/positions", "/report", "/backtest"):
        assert "봇 가상 거래" not in db_client.get(path).text


def test_refresh_stays_on_the_same_book(
    db_client: TestClient, both: Session, monkeypatch: pytest.MonkeyPatch
):
    seen: list[list[str]] = []
    monkeypatch.setattr(
        "app.routers.positions.recompute_tickers", lambda db, t, p: seen.append(list(t)) or []
    )
    login(db_client)
    url = "/positions/refresh"
    mine = db_client.post(url, follow_redirects=False).headers["location"]
    bot = db_client.post(url, data={"book": "screen"}, follow_redirects=False).headers["location"]
    assert seen == [["MEEX"], ["BOTX"]]
    assert "book=" not in mine and "book=screen" in bot


def test_api_and_mcp_default_to_my_book(
    db_client: TestClient, both: Session, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(settings, "api_token", "t")

    def get(path: str) -> Any:
        return db_client.get(f"/api/v1{path}", headers={"Authorization": "Bearer t"}).json()

    assert [p["ticker"] for p in get("/positions")] == ["MEEX"]
    assert [p["ticker"] for p in get("/positions?book=screen")] == ["BOTX"]
    assert (get("/scorecard")["buy"]["n"], get("/scorecard?book=screen")["buy"]["n"]) == (0, 1)
    assert {d["ticker"]: d["book"] for d in get("/decisions")} == {"BOTX": SCREEN, "MEEX": MINE}
    assert [d["ticker"] for d in get("/decisions?book=mine")] == ["MEEX"]

    held = _positions(both, svc(both))
    assert "MEEX" in held and "BOTX" not in held and "봇 가상 보유 1종목" in held
    card = _scorecard(both)
    assert card.index("[내 거래]") < card.index("[봇 가상 거래]")


def test_export_marks_the_book(db_client: TestClient, both: Session):
    login(db_client)
    lines = db_client.get("/trades/export.csv").text.splitlines()
    assert lines[0].endswith(",book")
    assert {ln.rsplit(",", 1)[1] for ln in lines[1:]} == {MINE, SCREEN}


def test_paper_trades_stay_out_of_real_fifo(db_session: Session):
    """연습 체결이 같은 종목의 실제 체결과 짝지어지지 않는다 (2026-12-23 운영 DB에서 섞였다)."""

    def trade(day: date, side: str, qty: int, price: int, paper: bool) -> Fill:
        d = Decision(
            ticker="ZZZT", side=side, source="consult" if paper else "csv", decided_on=day,
            reason_tags=[], similar_ids=[], user_action="executed",
            context={"origin": "paper"} if paper else {},
        )  # fmt: skip
        f = Fill(
            decision=d, ticker="ZZZT", side=side, trade_date=day, price=Decimal(price),
            quantity=Decimal(qty), dedup_key=f"{'manual:' if paper else 'x:'}{day}{side}{qty}",
        )  # fmt: skip
        db_session.add_all([d, f])
        return f

    real_buy = trade(ago(10), "buy", 100, 50, paper=False)
    paper_buy = trade(ago(8), "buy", 30, 40, paper=True)
    paper_sell = trade(ago(7), "sell", 30, 44, paper=True)
    real_sell = trade(ago(5), "sell", 100, 45, paper=False)
    db_session.flush()
    assert paper_buy.book == PAPER and real_buy.book == MINE
    recompute_tickers(db_session, ["ZZZT"], svc(db_session))
    pairs = {(m.buy_fill_id, m.sell_fill_id) for m in db_session.scalars(select(LotMatch))}
    assert pairs == {(real_buy.id, real_sell.id), (paper_buy.id, paper_sell.id)}
    assert db_session.scalar(select(Decision.id).where(Decision.book == PAPER).limit(1))


# ── 야수의 심장: 실제 단타 전적 · 빠른 기록 ──


@pytest.fixture
def quick(
    db_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> TestClient:
    monkeypatch.setattr("app.routers.consult.PriceService", svc)
    for i in range(4):  # 가져온 실제 매매: 단타 표시 없이 당일 청산
        won = closed(i != 0, ago(30 + i)) | {"holding_days": 0}
        add(db_session, MINE, ago(30 + i), ticker="SOXL", outcome=won)
    add(
        db_session,
        MINE,
        ago(90),
        ticker="SOXL",
        outcome=closed(False, ago(40)) | {"holding_days": 50},
    )
    login(db_client)
    return db_client


def test_quick_day_trade_record_judges_against_real_short_holds(
    quick: TestClient, db_session: Session
):
    form = {
        "ticker": "soxl",
        "target_price": "140",
        "stop_price": "120",
        "reason_text": "급락 반등",
    }
    page = quick.post("/consult/beast", data=form, follow_redirects=False)
    assert page.status_code == 303
    d = db_session.scalars(select(Decision).where(Decision.source == "consult")).one()
    assert page.headers["location"] == f"/consult/{d.id}"
    assert (d.ticker, d.horizon_days, d.target_price, d.stop_price) == ("SOXL", 1, 140, 120)
    detail = d.verdict_detail or {}
    assert (d.context or {})["mode"] == "beast" and d.book == MINE and d.reason_text == "급락 반등"
    assert d.verdict is not None and detail["history_size"] == 4  # 50일 든 매매는 뺀다
    assert d.reason_tags == ["dip_buy"]  # 적은 글에서 추정
    assert "3일 안에 판 매매" in quick.get(f"/consult/{d.id}").text


def test_quick_record_refuses_without_a_full_plan(quick: TestClient, db_session: Session):
    for bad in ({"stop_price": ""}, {"stop_price": "150"}, {"horizon_days": "5"}, {"ticker": "!!"}):
        form = {"ticker": "SOXL", "target_price": "140", "stop_price": "120"} | bad
        page = quick.post("/consult/beast", data=form, follow_redirects=False)
        assert page.status_code == 200 and 'class="flag high"' in page.text
    assert db_session.scalars(select(Decision).where(Decision.source == "consult")).all() == []


def test_days_fills_attach_to_the_quick_record(quick: TestClient, db_session: Session):
    """그날 여러 번 산 체결이 가져오기에서 모두 그 단타 기록에 붙는다 (실행/보류를 안 눌렀어도)."""
    quick.post(
        "/consult/beast", data={"ticker": "SOXL", "target_price": "140", "stop_price": "120"}
    )
    d = db_session.scalars(select(Decision).where(Decision.source == "consult")).one()
    buys = [
        ParsedFill(
            "SOXL", "buy", TODAY, i, Decimal(130 + i), Decimal(10), Decimal(0), f"meritz:b{i}"
        )
        for i in range(3)
    ]
    sell = ParsedFill("SOXL", "sell", TODAY, 9, Decimal(135), Decimal(30), Decimal(0), "meritz:s")
    import_fills(db_session, [*buys, sell])
    db_session.refresh(d)
    assert sorted(f.dedup_key for f in d.fills) == ["meritz:b0", "meritz:b1", "meritz:b2"]
    assert d.user_action == "executed"
