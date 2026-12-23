"""돈으로 본 성적: 리포트·매매 기록·보유 현황 화면이 금액 키가 있을 때와 없을 때 모두 렌더되는지."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.books import ORIGIN_KEY, SCREEN
from app.config import settings
from app.models import Decision, Fill, PriceBar
from app.web import usd
from tests.conftest import login

TODAY = date.today()
MONEY_KEYS = ("invested", "closed_cost", "realized_pnl", "entry_kind", "prior_qty", "prior_return")


def closed_buy(
    db: Session,
    pnl: float,
    held: int,
    entry: str = "new",
    invested: float = 1000.0,
    ticker: str = "ZZZT",
    money: bool = True,
    book: str | None = None,
) -> Decision:
    """청산된 매수 결정 (outcome을 직접 채운 가짜 데이터)."""
    opened = TODAY - timedelta(days=held + 30)
    outcome: dict[str, Any] = {
        "status": "closed",
        "opened_on": opened.isoformat(),
        "closed_on": (opened + timedelta(days=held)).isoformat(),
        "holding_days": held,
        "realized_return": round(pnl / invested, 4),
        "win": pnl > 0,
        "invested": invested,
        "closed_cost": invested,
        "realized_pnl": pnl,
        "entry_kind": entry,
        "prior_qty": 0.0 if entry == "new" else 5.0,
        "prior_return": None if entry == "new" else -0.1,
    }
    if not money:
        outcome = {k: v for k, v in outcome.items() if k not in MONEY_KEYS}
    d = Decision(
        ticker=ticker,
        side="buy",
        source="csv",
        decided_on=opened,
        reason_tags=[],
        similar_ids=[],
        outcome=outcome,
        context={ORIGIN_KEY: book} if book else None,
    )
    db.add(d)
    db.flush()
    return d


def seed_history(db: Session, money: bool = True) -> None:
    """짧게 든 매매는 조금씩 벌고, 오래 물타기한 매매에서 크게 잃은 기록."""
    for i in range(6):
        closed_buy(db, 40.0 + i, held=2, invested=300.0 + 10 * i, money=money)
    for i in range(3):
        closed_buy(
            db, -1234.0 - i, held=60, entry="add_down", invested=4000.0, ticker="LOSS", money=money
        )


def test_usd_filter():
    assert usd(1234.4) == "+$1,234"
    assert usd(-1234.5678, 2) == "-$1,234.57"
    assert usd(0.0) == "$0" and usd(-0.4) == "$0"  # 반올림해 0이면 부호를 떼어 낸다
    assert usd(None) == "–"


def test_report_shows_money_block(db_client: TestClient, db_session: Session):
    seed_history(db_session)
    login(db_client)
    resp = db_client.get("/report")
    assert resp.status_code == 200, resp.text[:300]
    html = resp.text
    assert "돈으로 본 성적" in html
    assert html.index("청산된 매수") < html.index("돈으로 본 성적") < html.index("반복되는 실수")
    # 합계: 수익 6건 +$255, 손실 3건 -$3,705
    assert '<strong class="down">-$3,450</strong>' in html
    assert '<strong class="up">+$255</strong>' in html
    assert '<strong class="down">-$3,705</strong>' in html
    # 손익비 0.03 → 손익이 0이 되는 승률 97%, 실제 67%
    assert "<strong>97%</strong>" in html and "<strong>67%</strong>" in html
    for title in (
        "보유 기간별",
        "진입 방식별",
        "매수 금액별",
        "가장 크게 잃은 매매",
        "가장 크게 번 매매",
    ):
        assert title in html
    for label in (
        "1~3일",
        "31일 넘게",
        "새로 진입",
        "물타기",
        "작게 (하위 25%)",
        "크게 (상위 25%)",
    ):
        assert label in html
    assert "잃은 돈의 <strong>33%</strong>는 가장 크게 잃은 1건(LOSS" in html
    # 습관 묶음이 '반복되는 실수'에도 문장으로 올라온다
    assert "31일 넘게 든 매매 3건 중 0건 수익" in html
    assert "투자 자문이 아닙니다" in html


def test_report_renders_without_money_keys(db_client: TestClient, db_session: Session):
    """재계산 전 데이터: 금액 키가 없으면 0을 보여 주지 않고 블록을 숨긴다."""
    seed_history(db_session, money=False)
    login(db_client)
    resp = db_client.get("/report")
    assert resp.status_code == 200, resp.text[:300]
    assert "돈으로 본 성적" not in resp.text and "$" not in resp.text
    assert "반복되는 실수" in resp.text and "청산된 매수" in resp.text


def test_report_counts_only_trades_with_amounts(db_client: TestClient, db_session: Session):
    seed_history(db_session)
    closed_buy(db_session, 999.0, held=5, money=False)
    login(db_client)
    html = db_client.get("/report").text
    assert "청산된 매수 10건 중 금액이 기록된 9건만 셌어요" in html
    assert '<strong class="down">-$3,450</strong>' in html


def test_report_money_stays_in_its_book(db_client: TestClient, db_session: Session):
    closed_buy(db_session, -500.0, held=3, book=SCREEN)
    login(db_client)
    assert "돈으로 본 성적" not in db_client.get("/report").text
    assert "-$500" in db_client.get("/report?book=screen").text


def test_trades_show_dollars_only_when_recorded(db_client: TestClient, db_session: Session):
    paid = closed_buy(db_session, -1234.5, held=60)
    bare = closed_buy(db_session, 50.0, held=2, ticker="BARE", money=False)
    login(db_client)

    listing = db_client.get("/trades")
    assert listing.status_code == 200
    assert listing.text.count("<small>-$1,234.50</small>") == 1 and "+$" not in listing.text

    detail = db_client.get(f"/trades/{paid.id}")
    assert detail.status_code == 200
    assert "실현 손익" in detail.text and '<b class="down">-$1,234.50</b>' in detail.text
    assert "매수 금액" in detail.text and "$1,000.00" in detail.text

    old = db_client.get(f"/trades/{bare.id}")
    assert old.status_code == 200
    assert "실현 손익" not in old.text and "매수 금액" not in old.text


def _hold(db: Session, opened: date, price: str, last_close: float) -> None:
    d = Decision(
        ticker="HELD", side="buy", source="csv", decided_on=opened, reason_tags=[], similar_ids=[]
    )
    db.add(d)
    db.flush()
    db.add_all(
        [
            Fill(
                decision_id=d.id,
                ticker="HELD",
                side="buy",
                trade_date=opened,
                price=Decimal(price),
                quantity=Decimal(10),
                dedup_key="held-1",
            ),
            PriceBar(ticker="HELD", day=TODAY, close=last_close, adj_close=last_close, volume=1000),
        ]
    )
    db.flush()


def test_positions_show_my_record_for_this_holding_period(
    db_client: TestClient, db_session: Session
):
    for _ in range(4):
        closed_buy(db_session, -300.0, held=60)
    closed_buy(db_session, 100.0, held=45)
    _hold(db_session, TODAY - timedelta(days=41), "100", 87.7)
    login(db_client)
    resp = db_client.get("/positions")
    assert resp.status_code == 200, resp.text[:300]
    assert (
        "41일째 들고 있고 지금 -12.3%예요. 과거에 31일 넘게 든 내 매수 5건 중 "
        "수익으로 끝난 건 1건(20%), 보통 -30.0%였어요."
    ) in resp.text


def test_positions_habit_alert_ignores_other_books(db_client: TestClient, db_session: Session):
    for _ in range(4):
        closed_buy(db_session, -300.0, held=60, book=SCREEN)  # 봇의 전적은 내 습관이 아니다
    _hold(db_session, TODAY - timedelta(days=41), "100", 87.7)
    login(db_client)
    resp = db_client.get("/positions")
    assert resp.status_code == 200
    assert "HELD" in resp.text and "과거에" not in resp.text


def test_api_report_carries_the_same_money_numbers(
    db_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    """/api/v1/report는 리포트를 통째로 직렬화한다 — 새 묶음도 JSON으로 나가야 한다."""
    monkeypatch.setattr(settings, "api_token", "t")
    seed_history(db_session)
    resp = db_client.get("/api/v1/report", headers={"Authorization": "Bearer t"})
    assert resp.status_code == 200, resp.text[:300]
    rep = resp.json()
    assert rep["money"]["total"] == -3450.0 and rep["money"]["losers"] == 3
    assert [g["label"] for g in rep["by_hold"]] == ["1~3일", "31일 넘게"]
    assert rep["by_hold"][1]["pnl"] == -3705.0
    assert [g["key"] for g in rep["by_entry"]] == ["new", "add_down"]
