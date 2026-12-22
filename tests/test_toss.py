"""토스증권 체결 가져오기 — 조회 전용 보장·연속조회·거래일·중복 방지. 네트워크는 쓰지 않는다."""

import io
import os
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import cli
from app.config import settings
from app.models import Decision, Fill
from app.services.importer import toss
from app.services.importer.csv_parser import ParsedFill
from app.services.importer.pipeline import import_fills
from app.services.market.provider import us_trading_day

THROUGH = date(2026, 12, 21)
SECRET = "s3cret-value"
Handler = Callable[[httpx.Request], httpx.Response]


def order(oid: str = "o1", **over: Any) -> dict[str, Any]:
    """명세(1.2.32)의 주문 응답 모양. 한국 시각 12-12 00:30 = 미국 12-11 정규장."""
    execution = {
        "filledQuantity": "5",
        "averageFilledPrice": "185.25",
        "filledAmount": "926.25",
        "commission": "0.92",
        "tax": "0.03",
        "filledAt": "2026-12-12T00:30:05+09:00",
        "settlementDate": "2026-12-15",
    } | over.pop("execution", {})
    base = {
        "orderId": oid,
        "symbol": "AAPL",
        "side": "BUY",
        "orderType": "LIMIT",
        "timeInForce": "DAY",
        "status": "FILLED",
        "price": "185.5",
        "quantity": "5",
        "orderAmount": None,
        "currency": "USD",
        "orderedAt": "2026-12-12T00:30:00+09:00",
        "canceledAt": None,
        "execution": execution,
    }
    return base | over


def client(handler: Handler, waits: list[float] | None = None) -> toss.TossClient:
    http = httpx.Client(base_url=toss.BASE_URL, transport=httpx.MockTransport(handler))
    record = waits if waits is not None else []
    return toss.TossClient("id", SECRET, http=http, sleep=record.append)


def api(pages: list[dict[str, Any]], calls: list[httpx.Request]) -> Handler:
    queue = list(pages)

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        if req.url.path == toss.TOKEN:
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 86400})
        if req.url.path == toss.ACCOUNTS:
            return httpx.Response(200, json={"result": [{"accountSeq": 7}]})
        return httpx.Response(200, json={"result": queue.pop(0)})

    return handler


def page(*orders: dict[str, Any], cursor: str | None = None) -> dict[str, Any]:
    return {"orders": list(orders), "nextCursor": cursor, "hasNext": cursor is not None}


# ── 클라이언트 ──


def test_only_reads_can_be_sent():
    """주문 생성은 조회와 경로가 같다 — 메서드까지 막혀야 한다."""
    sent: list[httpx.Request] = []
    c = client(api([], sent))
    for method, path in [
        ("POST", toss.ORDERS),
        ("POST", f"{toss.ORDERS}/x/cancel"),
        ("POST", f"{toss.ORDERS}/x/modify"),
        ("POST", "/api/v1/conditional-orders"),
        ("DELETE", "/api/v1/conditional-orders/x"),
    ]:
        with pytest.raises(toss.TossError, match="조회 전용"):
            c._send(method, path)
    assert sent == []


def test_follows_cursor_to_the_end():
    calls: list[httpx.Request] = []
    c = client(api([page(order("a"), cursor="c1"), page(order("b"))], calls))
    got = toss.fetch_orders(c, date(2026, 12, 1), THROUGH)
    assert len(got.fills) == 2
    first, second = [r for r in calls if r.url.path == toss.ORDERS]
    assert dict(first.url.params) == {"status": "CLOSED", "limit": "100", "from": "2026-12-01"}
    assert second.url.params["cursor"] == "c1"
    assert first.headers["X-Tossinvest-Account"] == "7"
    assert first.headers["Authorization"] == "Bearer tok"
    assert sum(r.url.path == toss.TOKEN for r in calls) == 1  # 토큰은 한 번만 (재발급은 무효화)


def test_stuck_cursor_is_an_error_not_partial_data():
    c = client(api([page(order("a"), cursor="same"), page(order("b"), cursor="same")], []))
    with pytest.raises(toss.TossError, match="끝까지"):
        c.closed_orders(7, None)


def test_retries_revoked_token_and_rate_limit():
    replies = [
        httpx.Response(401, json={"error": {"code": "token-revoked", "message": "x"}}),
        httpx.Response(429, headers={"Retry-After": "2"}, json={"error": {"code": "r"}}),
        httpx.Response(200, json={"result": [{"accountSeq": 1}]}),
    ]
    tokens: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == toss.TOKEN:
            tokens.append(1)
            return httpx.Response(200, json={"access_token": f"t{len(tokens)}"})
        return replies.pop(0)

    waits: list[float] = []
    assert client(handler, waits).accounts() == [1]
    assert len(tokens) == 2
    assert max(waits) >= 2


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (401, {"error": "invalid_client", "error_description": "bad"}, "TOSS_CLIENT_ID"),
        (403, {"error": "access_denied", "error_description": "IP"}, "허용 IP"),
    ],
)
def test_token_errors_explain_what_to_fix(status: int, body: dict[str, str], expected: str):
    with pytest.raises(toss.TossError, match=expected) as e:
        client(lambda _: httpx.Response(status, json=body)).accounts()
    assert SECRET not in str(e.value)


def test_html_and_network_failures_are_readable():
    with pytest.raises(toss.TossError, match="읽지 못했어요"):
        client(lambda _: httpx.Response(200, text="<html>blocked</html>")).accounts()

    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"boom {SECRET}")

    with pytest.raises(toss.TossError, match="연결하지 못했어요") as e:
        client(down).accounts()
    assert SECRET not in str(e.value)


def test_missing_keys_stop_before_any_request():
    with pytest.raises(toss.TossError, match="TOSS_CLIENT_ID"):
        toss.TossClient("", "")


# ── 주문 → 체결 ──


@pytest.mark.parametrize(
    ("kst", "expected"),
    [
        ("2026-12-12T00:30:00+09:00", date(2026, 12, 11)),  # 정규장 (겨울 23:30~06:00)
        ("2026-12-12T09:59:59+09:00", date(2026, 12, 11)),  # 애프터마켓 끝 직전
        ("2026-12-14T10:00:00+09:00", date(2026, 12, 14)),  # 데이마켓 = 새 거래일
        ("2026-07-10T08:59:59+09:00", date(2026, 7, 9)),  # 서머타임은 한 시간 빠르다
        ("2026-07-10T09:00:00+09:00", date(2026, 7, 10)),
    ],
)
def test_us_trading_day(kst: str, expected: date):
    assert us_trading_day(datetime.fromisoformat(kst)) == expected


def test_completed_through_excludes_day_in_progress():
    assert toss.completed_through(datetime(2026, 12, 22, 14, tzinfo=UTC)) == date(2026, 12, 21)
    assert toss.completed_through(datetime(2026, 12, 23, 1, tzinfo=UTC)) == date(2026, 12, 22)


def test_order_becomes_fill_with_fee_and_tax():
    (f,) = toss.parse_orders([order()], THROUGH).fills
    assert (f.ticker, f.side, f.trade_date) == ("AAPL", "buy", date(2026, 12, 11))
    assert (f.price, f.quantity, f.fee) == (Decimal("185.25"), Decimal(5), Decimal("0.95"))
    assert f.dedup_key.startswith("toss:") and len(f.dedup_key) <= 64


def test_partial_then_canceled_counts_but_unfilled_does_not():
    partial = order("p", status="CANCELED", execution={"filledQuantity": "0.5"})
    empty = {"filledQuantity": "0", "averageFilledPrice": None, "filledAt": None}
    got = toss.parse_orders([partial, order("c", status="CANCELED", execution=empty)], THROUGH)
    assert [f.quantity for f in got.fills] == [Decimal("0.5")]
    assert got.skipped == []


def test_domestic_open_day_and_broken_rows_are_reported():
    got = toss.parse_orders(
        [
            order("k", symbol="005930", currency="KRW"),
            order("t", execution={"filledAt": "2026-12-22T23:40:00+09:00"}),
            order("n", execution={"averageFilledPrice": None}),
            order("z", execution={"filledAt": "2026-12-12T00:30:05"}),  # 시간대 없음
            order("s", side="SHORT"),
        ],
        THROUGH,
    )
    assert got.fills == [] and got.domestic == 1
    assert len(got.skipped) == 4
    assert "아직 안 끝났어요" in got.skipped[0][1]


def test_same_day_order_is_by_time_and_class_shares_use_yahoo_symbol():
    rows = [
        order("late", side="SELL", execution={"filledAt": "2026-12-12T03:00:00+09:00"}),
        order("early", symbol="BRK.B"),
        order("early", symbol="BRK.B"),  # 페이지 경계에서 같은 주문이 두 번 와도 한 번만
    ]
    got = toss.parse_orders(rows, THROUGH).fills
    assert [(f.ticker, f.side, f.seq) for f in got] == [("BRK-B", "buy", 0), ("AAPL", "sell", 1)]


# ── 저장 전 거르기 ──


def _csv(day: date, qty: int, ticker: str = "AAPL") -> ParsedFill:
    return ParsedFill(ticker, "buy", day, 0, Decimal("185.25"), Decimal(qty), Decimal(0), f"k{qty}")


def _decision(db: Session, **over: Any) -> None:
    base: dict[str, Any] = {
        "ticker": "AAPL",
        "side": "buy",
        "source": "consult",
        "decided_on": date(2026, 12, 11),
        "reason_tags": [],
        "similar_ids": [],
        "user_action": "executed",
    }
    db.add(Decision(**(base | over)))
    db.flush()


def test_second_import_adds_nothing(db_session: Session):
    fills = toss.parse_orders([order("a"), order("b")], THROUGH).fills
    plan = toss.plan_import(db_session, fills)
    assert len(plan.new) == 2
    import_fills(db_session, plan.new)
    again = toss.plan_import(db_session, fills)
    assert (again.new, again.already, again.held_back) == ([], 2, [])


@pytest.mark.parametrize("csv_day", [date(2026, 12, 10), date(2026, 12, 11), date(2026, 12, 12)])
def test_trade_already_in_csv_is_not_counted_twice(db_session: Session, csv_day: date):
    import_fills(db_session, [_csv(csv_day, 5)])
    plan = toss.plan_import(db_session, toss.parse_orders([order()], THROUGH).fills)
    assert (plan.new, plan.already) == ([], 1)


def test_csv_with_other_quantity_is_held_back(db_session: Session):
    import_fills(db_session, [_csv(date(2026, 12, 11), 3)])
    plan = toss.plan_import(db_session, toss.parse_orders([order()], THROUGH).fills)
    assert plan.new == [] and "CSV" in plan.held_back[0][1]


def test_screener_paper_trades_never_mix_with_real_ones(db_session: Session):
    _decision(db_session, context={"origin": "screen"})
    plan = toss.plan_import(db_session, toss.parse_orders([order()], THROUGH).fills)
    assert plan.new == [] and "가상 체결" in plan.held_back[0][1]


def test_links_to_my_consult(db_session: Session):
    _decision(db_session, user_action="pending", context={})
    plan = toss.plan_import(db_session, toss.parse_orders([order()], THROUGH).fills)
    assert import_fills(db_session, plan.new).linked_decisions == 1


# ── 명령 ──


def test_preview_changes_nothing(db_session: Session, monkeypatch: pytest.MonkeyPatch):
    class Ctx:
        def __enter__(self) -> Session:
            return db_session

        def __exit__(self, *_: object) -> None: ...

    monkeypatch.setattr("app.db.SessionLocal", Ctx)
    monkeypatch.setattr("app.schema.ensure_schema", lambda: None)
    fake = client(api([page(order())], []))
    monkeypatch.setattr(toss, "TossClient", lambda *_: fake)
    before = db_session.scalar(select(func.count()).select_from(Fill))
    out = io.StringIO()
    assert cli.toss(None, yes=False, out=out) == 0
    text = out.getvalue()
    assert "2026-12-11 AAPL 매수 5주 @ $185.25 · 수수료·세금 $0.95" in text
    assert "아직 아무것도 바꾸지 않았어요" in text
    assert db_session.scalar(select(func.count()).select_from(Fill)) == before


def test_command_without_keys_explains(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(settings, "toss_client_id", "")
    assert cli.main(["toss"]) == 1
    assert "TOSS_CLIENT_ID" in capsys.readouterr().err


@pytest.mark.skipif(os.name == "nt", reason="윈도는 POSIX 권한이 없다")
def test_setup_saves_privately_and_never_prints_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    env = tmp_path / ".env"
    env.write_text("APP_PASSWORD='pw'\nTOSS_CLIENT_ID=old\n# 메모\n", encoding="utf-8")
    env.chmod(0o644)
    monkeypatch.setattr(cli, "HOME_DIR", tmp_path)
    fake = client(api([], []))
    monkeypatch.setattr(toss, "TossClient", lambda *_: fake)
    answers = iter(["tsck_live_abc123", " sk-SECRET-99 \n"])
    out = io.StringIO()
    assert cli.toss_setup(lambda _: next(answers), out) == 0
    lines = env.read_text(encoding="utf-8").splitlines()
    assert lines[:2] == ["APP_PASSWORD='pw'", "# 메모"]
    assert lines[2:] == ["TOSS_CLIENT_ID=tsck_live_abc123", "TOSS_CLIENT_SECRET=sk-SECRET-99"]
    assert env.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in tmp_path.iterdir()] == [".env"]
    assert "계좌 1개" in out.getvalue()
    assert "abc123" not in out.getvalue() and "SECRET-99" not in out.getvalue()


def test_setup_refuses_odd_input_and_non_terminals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(cli, "HOME_DIR", tmp_path)
    with pytest.raises(toss.TossError, match="터미널"):
        cli.toss_setup(None)
    with pytest.raises(toss.TossError, match="모양이 이상해요") as e:
        cli.toss_setup(lambda _: "bad value\nAPP_PASSWORD=x")
    assert "bad value" not in str(e.value)
    assert not (tmp_path / ".env").exists()
