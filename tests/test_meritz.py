"""메리츠증권 체결 가져오기 — 조회 전용 보장·연속조회·중복 방지·키 보관. 네트워크는 쓰지 않는다."""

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
from app.services.importer import meritz
from app.services.importer.csv_parser import ParsedFill
from app.services.importer.pipeline import import_fills

THROUGH = date(2026, 12, 22)
KEY, SECRET = "PKey-abcdef123456", "SECRET-zyx987654"
Handler = Callable[[httpx.Request], httpx.Response]


def row(no: str = "1", **over: Any) -> dict[str, Any]:
    """명세(2026-12-07판)의 주문체결내역 한 행."""
    return {
        "oder_date": "20261211",
        "oder_no": no,
        "orgl_oder_no": "0",
        "iscd": "PLTR.OQ",
        "seln_byov_clcd": "2",
        "oder_dqty": "5.000000",
        "cntg_dqty": "5.000000",
        "cntg_crnc_prc": "185.2500",
        "ovrs_stck_mrkt_tr_cls_code": "01",
        "crcd": "USD",
        "oder_exec_ymdh": f"2026-12-11 23:40:{int(no) % 60:02d}",
        "cntg_ymdh": f"2026-12-11 23:41:{int(no) % 60:02d}",
    } | over


def client(handler: Handler, waits: list[float] | None = None) -> meritz.MeritzClient:
    http = httpx.Client(base_url=meritz.BASE_URL, transport=httpx.MockTransport(handler))
    record = waits if waits is not None else []
    return meritz.MeritzClient(KEY, SECRET, http=http, sleep=record.append)


def api(pages: list[dict[str, Any]], calls: list[httpx.Request]) -> Handler:
    queue = list(pages)

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        if req.url.path == meritz.TOKEN_PATH:
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 43200})
        body = queue.pop(0)
        return httpx.Response(500 if body.get("rsp_cd", "")[:3] == "EGW" else 200, json=body)

    return handler


def page(*rows: dict[str, Any], key: str | None = None) -> dict[str, Any]:
    if key is None:
        return {"rsp_cd": "5766", "tr_cont": "0", "data": list(rows)}
    return {"rsp_cd": "5762", "tr_cont": "1", "tr_cont_key": key, "data": list(rows)}


# ── 클라이언트 ──


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/trading/v1/overseas/orders"),
        ("POST", meritz.ORDER_HISTORY),
        ("PUT", "/trading/v1/overseas/orders"),
        ("DELETE", "/trading/v1/overseas/orders"),
        ("POST", "/trading/v1/overseas/reserved-orders"),
        ("GET", "/accounts/v1/me/overseas/profit-loss"),
    ],
)
def test_refuses_anything_but_order_history(method: str, path: str):
    sent: list[httpx.Request] = []
    with pytest.raises(meritz.MeritzError, match="조회 전용"):
        client(api([], sent))._send(method, path)
    assert sent == []


def test_allowed_requests_are_exactly_two():
    """새 경로를 열려면 이 테스트를 고쳐야 한다 — 실계좌 주문이 섞이지 않게 하는 마지막 문."""
    assert set(meritz.ALLOWED) == {
        ("POST", "/oauth2/token"),
        ("GET", "/trading/v1/overseas/orders/history"),
    }


def test_follows_pages_and_returns_key_untouched():
    calls: list[httpx.Request] = []
    c = client(api([page(row("1"), key="K1   "), page(row("2"))], calls))
    got = meritz.fetch_orders(c, None, THROUGH)
    assert len(got.fills) == 2
    token, first, second = calls
    assert first.url.params["oder_sta_date"] == "00000000"
    assert first.url.params["oder_fin_date"] == "20261222"
    assert "tr_cont" not in first.url.params
    assert (second.url.params["tr_cont"], second.url.params["tr_cont_key"]) == ("1", "K1   ")
    assert (
        first.headers["authorization"] == "Bearer tok" and len(first.headers["mac_address"]) == 12
    )
    assert b"client_secret" in token.content and SECRET not in str(first.url)


def test_stuck_paging_is_an_error_not_partial_data():
    c = client(api([page(row("1"), key="same"), page(row("2"), key="same")], []))
    with pytest.raises(meritz.MeritzError, match="이어 받지 못했어요"):
        meritz.fetch_orders(c, None, THROUGH)


def test_retries_expired_token_and_rate_limit():
    calls: list[httpx.Request] = []
    replies = [{"rsp_cd": "EGW00123"}, {"rsp_cd": "EGW00200"}, page(row("1"))]
    waits: list[float] = []
    assert len(meritz.fetch_orders(client(api(replies, calls), waits), None, THROUGH).fills) == 1
    assert sum(r.url.path == meritz.TOKEN_PATH for r in calls) == 2
    assert max(waits) >= 0.5


def test_dropped_connection_is_retried_then_gives_up():
    ok, seen = api([page(row("1"))], []), []

    def flaky(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.path)
        if seen.count(meritz.ORDER_HISTORY) == 1 and req.url.path == meritz.ORDER_HISTORY:
            raise httpx.RemoteProtocolError("Server disconnected")
        return ok(req)

    waits: list[float] = []
    assert len(meritz.fetch_orders(client(flaky, waits), None, THROUGH).fills) == 1
    assert seen.count(meritz.ORDER_HISTORY) == 2 and max(waits) >= 1

    tries: list[int] = []

    def down(_: httpx.Request) -> httpx.Response:
        tries.append(1)
        raise httpx.ReadTimeout("slow")

    with pytest.raises(meritz.MeritzError, match="연결하지"):
        client(down).check()
    assert len(tries) == meritz.MAX_TRIES


def test_errors_never_contain_the_key():
    def denied(_: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error_code": "EGW00103", "error_description": "bad"})

    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"boom {SECRET}")

    def html(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>blocked</html>")

    for handler, text in ((denied, "--setup"), (down, "연결하지"), (html, "읽지 못했어요")):
        with pytest.raises(meritz.MeritzError, match=text) as e:
            client(handler).check()
        assert KEY not in str(e.value) and SECRET not in str(e.value)


# ── 주문 → 체결 ──


def test_rows_become_fills_in_time_order():
    rows = [
        row("9", seln_byov_clcd="1", iscd="BRK.B.NY", oder_exec_ymdh="2026-12-12 02:00:00"),
        row("3", cntg_dqty="0.500000"),
        row("4", cntg_dqty="0", cntg_crnc_prc="0"),
    ]
    got = meritz.parse_orders(rows, THROUGH)
    assert [(f.ticker, f.side, f.quantity, f.seq) for f in got.fills] == [
        ("PLTR", "buy", Decimal("0.5"), 0),
        ("BRK-B", "sell", Decimal(5), 1),
    ]
    assert got.fills[0].trade_date == date(2026, 12, 11) and got.unfilled == 1
    assert got.fills[0].price == Decimal("185.25")
    assert all(len(f.dedup_key) <= 64 for f in got.fills)


def test_order_follows_placement_not_last_fill_time():
    """나눠 체결된 매수(마지막 체결 22:05:33)와 그 사이에 접수·체결된 매도(22:05:20).

    체결 시각으로 세우면 매도가 앞에 와서 산 적 없는 주식을 판 것이 된다.
    """
    rows = [
        row("7", seln_byov_clcd="1", cntg_dqty="294", oder_exec_ymdh="2026-12-11 22:04:56",
            cntg_ymdh="2026-12-11 22:05:20"),
        row("6", cntg_dqty="394", oder_exec_ymdh="2026-12-11 22:04:44",
            cntg_ymdh="2026-12-11 22:05:33"),
        row("8", seln_byov_clcd="1", cntg_dqty="100", oder_exec_ymdh="",
            cntg_ymdh="2026-12-11 22:09:50"),
    ]  # fmt: skip
    got = meritz.parse_orders(rows, THROUGH).fills
    assert [(f.side, f.quantity) for f in got] == [
        ("buy", Decimal(394)),
        ("sell", Decimal(294)),
        ("sell", Decimal(100)),
    ]
    held = Decimal(0)
    for f in got:
        held += f.quantity if f.side == "buy" else -f.quantity
        assert held >= 0


def test_order_time_is_korean_time_and_survives_reordering():
    """접수 시각은 한국 시간이다: 12-12 00:10 KST = 12-11 15:10 UTC = 미국 12-11 거래일의 오전.

    순서를 다시 매길 때(seq)도 따라가야 한다 — '상담이 주문보다 먼저였나'를 이 값으로 가린다.
    """
    rows = [
        row("2", oder_exec_ymdh="2026-12-12 00:10:00"),
        row("1", oder_exec_ymdh="2026-12-11 23:40:01"),
    ]
    got = meritz.parse_orders(rows, THROUGH).fills
    assert [f.seq for f in got] == [0, 1]
    assert [f.placed_at for f in got] == [
        datetime(2026, 12, 11, 14, 40, 1, tzinfo=UTC),
        datetime(2026, 12, 11, 15, 10, tzinfo=UTC),
    ]
    assert all(f.placed_at is not None and f.placed_at.utcoffset() is not None for f in got)


@pytest.mark.parametrize(
    "raw", ["", None, "20261211234001", "2026-12-11", "2026-13-40 99:00:00", "어제"]
)
def test_order_time_missing_or_unreadable_is_none_not_a_guess(raw: Any):
    """접수 시각을 못 읽으면 체결 시각으로 대신하지 않는다.

    체결은 주문보다 늦어서, 그 사이에 적은 상담이 '주문보다 먼저'로 잘못 읽힌다.
    """
    got = meritz.parse_orders([row("1", oder_exec_ymdh=raw)], THROUGH).fills
    assert len(got) == 1
    assert got[0].placed_at is None


def test_csv_rows_have_no_order_time():
    fill = ParsedFill("ZZZT", "buy", date(2026, 3, 2), 0, Decimal(10), Decimal(1), Decimal(0), "k")
    assert fill.placed_at is None


def test_unreadable_rows_are_reported_not_dropped():
    rows = [
        row("1", ovrs_stck_mrkt_tr_cls_code="02", crcd="HKD", iscd="0700.HK"),
        row("2", oder_date="2026-12-11"),
        row("3", cntg_crnc_prc="0"),
        row("4", oder_date="20261223"),  # 아직 안 끝난 거래일
        row("5"),
        row("5"),
    ]
    got = meritz.parse_orders(rows, THROUGH)
    assert len(got.fills) == 1 and len(got.skipped) == 5
    assert any("아직 안 끝남" in why for _, why in got.skipped)


def test_completed_through_waits_for_after_hours():
    assert meritz.completed_through(datetime(2026, 12, 23, 0, tzinfo=UTC)) == date(2026, 12, 21)
    assert meritz.completed_through(datetime(2026, 12, 23, 2, tzinfo=UTC)) == date(2026, 12, 22)


# ── 저장 전 거르기 ──


def _csv(day: date, qty: int) -> ParsedFill:
    return ParsedFill("PLTR", "buy", day, 0, Decimal(185), Decimal(qty), Decimal(0), f"{day}{qty}")


def _fills(*rows: dict[str, Any]) -> list[ParsedFill]:
    return meritz.parse_orders(rows, THROUGH).fills


def test_second_import_adds_nothing(db_session: Session):
    fills = _fills(row("1"), row("2"))
    plan = meritz.plan_import(db_session, fills)
    assert len(plan.new) == 2
    import_fills(db_session, plan.new)
    again = meritz.plan_import(db_session, fills)
    assert (again.new, again.already, again.held_back) == ([], 2, [])


@pytest.mark.parametrize("csv_day", [date(2026, 12, 10), date(2026, 12, 11), date(2026, 12, 12)])
def test_trade_already_in_csv_is_not_counted_twice(db_session: Session, csv_day: date):
    import_fills(db_session, [_csv(csv_day, 5)])
    plan = meritz.plan_import(db_session, _fills(row("1")))
    assert (plan.new, plan.already) == ([], 1)


def test_new_trade_next_to_a_csv_day_is_kept(db_session: Session):
    """12-10은 CSV에 있고 12-11은 새 거래 — 수량이 같아도 하루 차이로 착각하지 않는다."""
    import_fills(db_session, [_csv(date(2026, 12, 10), 5)])
    plan = meritz.plan_import(db_session, _fills(row("1", oder_date="20261210"), row("2")))
    assert [f.trade_date for f in plan.new] == [date(2026, 12, 11)] and plan.already == 1


def test_csv_with_other_quantity_is_held_back(db_session: Session):
    import_fills(db_session, [_csv(date(2026, 12, 11), 3)])
    plan = meritz.plan_import(db_session, _fills(row("1")))
    assert plan.new == [] and "CSV" in plan.held_back[0][1]


def test_bot_trades_do_not_block_real_ones(db_session: Session):
    """봇이 같은 날 같은 종목을 같은 수량 샀어도 실제 체결은 들어오고 봇 체결은 그대로다."""
    bot = Decision(
        ticker="PLTR", side="buy", source="consult", decided_on=date(2026, 12, 11),
        reason_tags=[], similar_ids=[], user_action="executed", context={"origin": "screen"},
    )  # fmt: skip
    db_session.add(bot)
    db_session.add(
        Fill(
            decision=bot, ticker="PLTR", side="buy", trade_date=date(2026, 12, 11),
            price=Decimal(180), quantity=Decimal(5), dedup_key="manual:bot",
        )
    )  # fmt: skip
    db_session.flush()
    plan = meritz.plan_import(db_session, _fills(row("1")))
    assert len(plan.new) == 1
    import_fills(db_session, plan.new)
    assert [f.dedup_key for f in bot.fills] == ["manual:bot"]


# ── 명령 ──


def test_preview_changes_nothing(db_session: Session, monkeypatch: pytest.MonkeyPatch):
    class Ctx:
        def __enter__(self) -> Session:
            return db_session

        def __exit__(self, *_: object) -> None: ...

    fake = client(api([page(row("1"))], []))
    monkeypatch.setattr("app.db.SessionLocal", Ctx)
    monkeypatch.setattr("app.schema.ensure_schema", lambda: None)
    monkeypatch.setattr(meritz, "MeritzClient", lambda *_: fake)
    before = db_session.scalar(select(func.count()).select_from(Fill))
    out = io.StringIO()
    assert cli.meritz(None, yes=False, out=out) == 0
    assert "2026-12-11 PLTR 매수 5주 @ $185.25" in out.getvalue()
    assert "아직 아무것도 바꾸지 않았어요" in out.getvalue()
    assert db_session.scalar(select(func.count()).select_from(Fill)) == before


@pytest.mark.skipif(os.name == "nt", reason="윈도는 POSIX 권한이 없다")
def test_setup_saves_privately_and_never_prints_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    env = tmp_path / ".env"
    env.write_text("APP_PASSWORD='pw'\nMERITZ_APP_KEY=old\n# 메모\n", encoding="utf-8")
    env.chmod(0o644)
    monkeypatch.setattr(cli, "HOME_DIR", tmp_path)
    fake = client(api([page()], []))
    monkeypatch.setattr(meritz, "MeritzClient", lambda *_: fake)
    answers = iter([KEY, f" {SECRET} \n"])
    out = io.StringIO()
    assert cli.meritz_setup(lambda _: next(answers), out) == 0
    assert env.read_text(encoding="utf-8").splitlines() == [
        "APP_PASSWORD='pw'",
        "# 메모",
        f"MERITZ_APP_KEY={KEY}",
        f"MERITZ_APP_SECRET={SECRET}",
    ]
    assert env.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in tmp_path.iterdir()] == [".env"]
    assert KEY not in out.getvalue() and SECRET not in out.getvalue()


def test_setup_keeps_nothing_when_the_key_is_wrong(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(cli, "HOME_DIR", tmp_path)
    with pytest.raises(meritz.MeritzError, match="터미널"):
        cli.meritz_setup(None)
    with pytest.raises(meritz.MeritzError, match="모양이 이상해요"):
        cli.meritz_setup(lambda _: "bad value\nAPP_PASSWORD=x")
    fake = client(lambda _: httpx.Response(403, json={"error_code": "EGW00103"}))
    monkeypatch.setattr(meritz, "MeritzClient", lambda *_: fake)
    with pytest.raises(meritz.MeritzError, match="EGW00103"):
        cli.meritz_setup(lambda _: KEY)
    assert not (tmp_path / ".env").exists()


def test_command_without_keys_explains(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(settings, "meritz_app_key", "")
    assert cli.main(["meritz"]) == 1
    assert "--setup" in capsys.readouterr().err
