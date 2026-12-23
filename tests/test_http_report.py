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
    fees: float | None = None,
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
    if fees is not None:
        outcome["fees"] = fees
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


def seed_history(
    db: Session, money: bool = True, fees: float | None = None, loss_fees: float | None = None
) -> None:
    """짧게 든 매매는 조금씩 벌고, 오래 물타기한 매매에서 크게 잃은 기록."""
    for i in range(6):
        closed_buy(db, 40.0 + i, held=2, invested=300.0 + 10 * i, money=money, fees=fees)
    for i in range(3):
        closed_buy(
            db,
            -1234.0 - i,
            held=60,
            entry="add_down",
            invested=4000.0,
            ticker="LOSS",
            money=money,
            fees=fees if loss_fees is None else loss_fees,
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


FEE_CLAIM = "수수료 기준"  # 예전 머리말. 수수료가 0으로만 기록된 장부에서는 사실이 아니다


def test_report_says_fees_are_missing_when_none_were_recorded(
    db_client: TestClient, db_session: Session
):
    """증권사 응답에 수수료가 없어 fee=0으로 들어온 장부: 수수료까지 뺀 손익처럼 말하지 않는다."""
    seed_history(db_session, fees=0.0)
    login(db_client)
    html = db_client.get("/report").text
    assert "돈으로 본 성적" in html and FEE_CLAIM not in html
    assert "체결 기록에 수수료가 0으로 들어 있어, 수수료는 빠진 금액이에요" in html
    assert "(수수료 포함)" not in html  # 매수 금액별 표의 설명도 같이


def test_report_says_fees_are_included_only_when_they_are(
    db_client: TestClient, db_session: Session
):
    seed_history(db_session, fees=1.5)
    login(db_client)
    html = db_client.get("/report").text
    assert "기록된 수수료를 뺀 금액이에요" in html and "수수료는 빠진" not in html
    assert "매수 금액(수수료 포함)" in html


def test_report_counts_trades_without_fees_when_mixed(db_client: TestClient, db_session: Session):
    seed_history(db_session, fees=1.5, loss_fees=0.0)
    login(db_client)
    html = db_client.get("/report").text
    assert "9건 중 3건은 체결 기록에 수수료가 0으로 들어 있어" in html
    assert FEE_CLAIM not in html and "기록된 수수료를 뺀 금액이에요" not in html


def test_report_makes_no_fee_claim_when_fees_are_unknown(
    db_client: TestClient, db_session: Session
):
    """수수료 키가 없는 결과: 뺐다고도 빠졌다고도 말하지 않는다."""
    seed_history(db_session)
    login(db_client)
    html = db_client.get("/report").text
    assert "실제 체결가 기준 실현 손익(달러)이에요" in html
    assert "수수료" not in html.split("돈으로 본 성적")[1].split("보유 기간별")[0]


def test_report_holds_back_the_breakeven_sentence_on_two_trades(
    db_client: TestClient, db_session: Session
):
    """수익 1건·손실 1건(연습·봇 장부의 초기): 본전 승률을 단정하지 않고 표본이 적다고 적는다."""
    closed_buy(db_session, 20.0, held=2)
    closed_buy(db_session, -30.0, held=5)
    login(db_client)
    html = db_client.get("/report").text
    assert "돈으로 본 성적" in html and '<strong class="down">-$10</strong>' in html
    assert "손익이 0이 되는 승률" not in html
    assert "<small>손익비 · 표본 적음</small><strong>0.67</strong>" in html
    assert "수익 1건 · 손실 1건뿐이라 표본이 적어요" in html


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

    assert "(판 만큼)" not in detail.text  # 다 판 매수다

    old = db_client.get(f"/trades/{bare.id}")
    assert old.status_code == 200
    assert "실현 손익" not in old.text and "매수 금액" not in old.text


def test_partial_buy_keeps_dollars_away_from_the_unrealized_percent(
    db_client: TestClient, db_session: Session
):
    """일부만 판 매수: 목록의 %는 평가 수익률이라 실현 손익($)을 옆에 붙이지 않는다.

    상세 화면에서는 '판 만큼'이라고 밝혀서 보여 준다.
    """
    part = closed_buy(db_session, -31.3, held=20, ticker="PART")
    part.outcome = {
        **(part.outcome or {}),
        "status": "partial",
        "closed_on": None,
        "win": None,
        "realized_return": -0.0626,
        "mark_return": 0.265,
        "closed_cost": 500.0,
    }
    db_session.flush()
    login(db_client)

    listing = db_client.get("/trades")
    assert listing.status_code == 200
    assert "PART" in listing.text and "일부 매도" in listing.text
    assert '+26.5% <small class="muted">(평가)</small>' in listing.text
    assert "$" not in listing.text  # 이 장부의 유일한 결정이다: 달러가 어디에도 없어야 한다

    detail = db_client.get(f"/trades/{part.id}")
    assert detail.status_code == 200
    assert "<small>실현 손익 (판 만큼)</small>" in detail.text
    assert '<b class="down">-$31.30</b>' in detail.text
    assert "<small>평가 수익률</small>" in detail.text


def _hold(
    db: Session, opened: date, price: str, last_close: float, book: str | None = None
) -> None:
    d = Decision(
        ticker="HELD",
        side="buy",
        source="csv",
        decided_on=opened,
        reason_tags=[],
        similar_ids=[],
        context={ORIGIN_KEY: book} if book else None,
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


def test_positions_habit_alert_counts_buys_only(db_client: TestClient, db_session: Session):
    """매도 결정에도 보유일·승패가 있지만(승 = 판 뒤 안 오름) '내 매수 N건'에 섞이면 안 된다."""
    for _ in range(4):
        closed_buy(db_session, -300.0, held=60)
    closed_buy(db_session, 100.0, held=45)
    sold = TODAY - timedelta(days=90)
    for _ in range(3):  # 잘 판 매도 3건: 섞이면 8건 중 4건(50%)이 돼 알림이 사라진다
        db_session.add(
            Decision(
                ticker="ZZZT",
                side="sell",
                source="csv",
                decided_on=sold,
                reason_tags=[],
                similar_ids=[],
                outcome={
                    "sold_on": sold.isoformat(),
                    "realized_return": 0.1,
                    "holding_days": 60,
                    "post_exit_20d": -0.1,
                    "post_exit_on": (sold + timedelta(days=28)).isoformat(),
                    "proceeds": 1100.0,
                    "realized_pnl": 100.0,
                },
            )
        )
    db_session.flush()
    _hold(db_session, TODAY - timedelta(days=41), "100", 87.7)
    login(db_client)
    resp = db_client.get("/positions")
    assert resp.status_code == 200, resp.text[:300]
    assert "과거에 31일 넘게 든 내 매수 5건 중 수익으로 끝난 건 1건(20%)" in resp.text


def test_positions_habit_alert_ignores_other_books(db_client: TestClient, db_session: Session):
    for _ in range(4):
        closed_buy(db_session, -300.0, held=60, book=SCREEN)  # 봇의 전적은 내 습관이 아니다
    _hold(db_session, TODAY - timedelta(days=41), "100", 87.7)
    login(db_client)
    resp = db_client.get("/positions")
    assert resp.status_code == 200
    assert "HELD" in resp.text and "과거에" not in resp.text


def test_bot_book_is_not_called_mine(db_client: TestClient, db_session: Session):
    """봇 장부(?book=screen)의 전적은 봇의 것이다: 보유 알림도 리포트도 '내'라고 하지 않는다."""
    for _ in range(4):
        closed_buy(db_session, -300.0, held=60, book=SCREEN)
    for _ in range(3):
        closed_buy(db_session, 100.0, held=2, book=SCREEN)
    _hold(db_session, TODAY - timedelta(days=41), "100", 87.7, book=SCREEN)
    login(db_client)

    held = db_client.get("/positions?book=screen")
    assert held.status_code == 200, held.text[:300]
    assert "과거에 31일 넘게 든 봇 매수 4건 중 수익으로 끝난 건 0건(0%)" in held.text
    assert "내 매수" not in held.text

    report = db_client.get("/report?book=screen")
    assert report.status_code == 200
    block = report.text.split("돈으로 본 성적")[1].split("반복되는 실수")[0]
    assert "봇의 실제 승률은 <strong>43%</strong>" in block
    assert "내 실제 승률" not in block and "내 청산 매수" not in block
    # 내 장부에서는 그대로 '내'
    closed_buy(db_session, -300.0, held=60)
    assert "내 실제 승률" not in db_client.get("/report").text  # 수익·손실 각 3건이 안 된다
    for _ in range(3):
        closed_buy(db_session, -300.0, held=60)
        closed_buy(db_session, 100.0, held=2)
    assert "내 실제 승률은 <strong>43%</strong>" in db_client.get("/report").text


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
