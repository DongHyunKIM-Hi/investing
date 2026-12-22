"""토스증권 Open API로 미국 주식 체결 내역을 가져온다 (조회 전용).

명세: https://openapi.tossinvest.com/openapi-docs/latest/openapi.json (1.2.32 기준).
키는 실계좌에 묶여 있고 조회 전용 권한이 따로 없다. 그래서 클라이언트가 ALLOWED에 있는 요청만
보낸다 — 주문은 조회와 경로가 같아(/api/v1/orders) 메서드까지 함께 본다.

- 주문 1건이 체결 1건이 된다. 나눠 체결된 주문은 평균 체결가·총수량으로 온다.
- 시각은 모두 KST라 미국 거래일로 바꿔 체결일로 쓴다 (us_trading_day).
- 수수료와 세금은 체결에 들어 있어 합쳐서 fee로 저장한다.
"""

import hashlib
import re
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Decision, Fill
from app.services.importer.csv_parser import ParsedFill
from app.services.manual import is_manual
from app.services.market.provider import us_trading_day

BASE_URL = "https://openapi.tossinvest.com"
TOKEN = "/oauth2/token"
ACCOUNTS = "/api/v1/accounts"
ORDERS = "/api/v1/orders"
ALLOWED = frozenset({("POST", TOKEN), ("GET", ACCOUNTS), ("GET", ORDERS)})

PAGE_LIMIT = 100  # 명세상 최대
MAX_PAGES = 500
MIN_INTERVAL = 0.25  # 초. 주문 조회 한도는 초당 5건
MAX_TRIES = 4
MAX_WAIT = 30.0  # Retry-After가 이보다 길면 기다리지 않고 멈춘다
TOKEN_ERRORS = frozenset({"invalid-token", "expired-token", "token-revoked"})
HINTS = {
    "invalid_client": ".env의 TOSS_CLIENT_ID·TOSS_CLIENT_SECRET을 다시 복사해 넣어 주세요.",
    "access_denied": "토스증권 WTS 설정 > Open API > 허용 IP 관리에 이 컴퓨터의 IP를 등록하세요.",
    "ip-not-allowed": "토스증권 WTS 설정 > Open API > 허용 IP 관리에 이 컴퓨터의 IP를 등록하세요.",
}

KEY_PREFIX = "toss:"
SCREEN_ORIGIN = "screen"  # 스크리너 봇의 가상 체결 (docs/ops-log.md)
SIDES = {"BUY": "buy", "SELL": "sell"}
SYMBOL = re.compile(r"^[A-Z]{1,5}([.-][A-Z]{1,2})?$")
ONE_DAY = timedelta(days=1)


class TossError(RuntimeError):
    """사용자에게 그대로 보여 줄 수 있는 오류 (키·토큰은 담지 않는다)."""


class TossClient:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if not client_id or not client_secret:
            raise TossError(
                "TOSS_CLIENT_ID·TOSS_CLIENT_SECRET이 없어요. ggeol toss --setup 으로 넣어 주세요."
            )
        self._id, self._secret = client_id, client_secret
        self._http = http or httpx.Client(base_url=BASE_URL, timeout=15)
        self._sleep = sleep
        self._token: str | None = None

    def accounts(self) -> list[int]:
        return [int(a["accountSeq"]) for a in self._get(ACCOUNTS) or []]

    def closed_orders(self, account: int, since: date | None) -> list[dict[str, Any]]:
        """종료된 주문 전부. 끝까지 못 받으면 일부만 돌려주지 않고 오류를 낸다."""
        params = {"status": "CLOSED", "limit": str(PAGE_LIMIT)}
        if since is not None:
            params["from"] = since.isoformat()
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for _ in range(MAX_PAGES):
            page = self._get(ORDERS, params, {"X-Tossinvest-Account": str(account)})
            rows += page["orders"]
            if not page["hasNext"]:
                return rows
            cursor = page["nextCursor"]
            if not cursor or cursor in seen:
                break
            seen.add(cursor)
            params["cursor"] = cursor
        raise TossError("주문 목록을 끝까지 받지 못했어요. --since로 기간을 줄여 다시 해 보세요.")

    def _get(
        self, path: str, params: Mapping[str, str] | None = None, headers: Mapping[str, str] = {}
    ) -> Any:
        for attempt in range(1, MAX_TRIES + 1):
            self._sleep(MIN_INTERVAL)
            auth = {"Authorization": f"Bearer {self._access_token()}", **headers}
            resp = self._send("GET", path, params=dict(params or {}), headers=auth)
            body = _json(resp)
            if resp.status_code == 200 and "result" in body:
                return body["result"]
            code, text = _error(resp.status_code, body)
            wait = _retry_after(resp)
            if attempt < MAX_TRIES and resp.status_code == 401 and code in TOKEN_ERRORS:
                self._token = None
            elif attempt < MAX_TRIES and resp.status_code == 429 and wait <= MAX_WAIT:
                self._sleep(wait * attempt)
            else:
                raise TossError(text)
        raise AssertionError("unreachable")

    def _access_token(self) -> str:
        if self._token is None:
            form = {
                "grant_type": "client_credentials",
                "client_id": self._id,
                "client_secret": self._secret,
            }
            resp = self._send("POST", TOKEN, data=form)
            body = _json(resp)
            if resp.status_code != 200 or not body.get("access_token"):
                raise TossError(_error(resp.status_code, body)[1])
            self._token = str(body["access_token"])
        return self._token

    def _send(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        if (method, path) not in ALLOWED:
            raise TossError(f"조회 전용이라 {method} {path} 는 보내지 않아요.")
        try:
            return self._http.request(method, path, **kwargs)
        except httpx.HTTPError as e:
            raise TossError(f"토스증권 서버에 연결하지 못했어요 ({type(e).__name__}).") from None


def _json(resp: httpx.Response) -> dict[str, Any]:
    try:
        body = resp.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise TossError(f"토스증권 응답을 읽지 못했어요 (HTTP {resp.status_code}).")
    return body


def _retry_after(resp: httpx.Response) -> float:
    try:
        return max(float(resp.headers.get("Retry-After", "1")), 1.0)
    except ValueError:
        return 1.0


def _error(status: int, body: Mapping[str, Any]) -> tuple[str, str]:
    """(코드, 보여 줄 문장). 조회 API는 error가 객체, 토큰 발급은 OAuth2 형식의 문자열이다."""
    err = body.get("error")
    if isinstance(err, dict):
        code, message = str(err.get("code") or "?"), str(err.get("message") or "")
        if err.get("requestId"):
            message += f" (문의용 요청 번호 {err['requestId']})"
    else:
        code, message = str(err or "?"), str(body.get("error_description") or "")
    hint = HINTS.get(code)
    return code, f"토스증권 오류 {status} {code}: {message}" + (f"\n  {hint}" if hint else "")


# ---- 순수 함수: 주문 → 체결 ----


@dataclass
class Orders:
    fills: list[ParsedFill] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (주문, 사유)
    domestic: int = 0  # 국내 주식 주문 수 (이 서비스는 미국 주식만)


def completed_through(now: datetime | None = None) -> date:
    """체결이 더 늘지 않는 마지막 미국 거래일."""
    return us_trading_day(now or datetime.now(UTC)) - ONE_DAY


def _number(raw: Any) -> Decimal | None:
    """없으면 0, 숫자가 아니면 None."""
    if raw is None:
        return Decimal(0)
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def parse_orders(rows: Iterable[Mapping[str, Any]], through: date) -> Orders:
    """체결된 미국 주식 주문만 체결로 바꾼다. 읽지 못한 주문은 버리지 않고 사유를 남긴다."""
    out = Orders()
    picked: dict[str, tuple[datetime, ParsedFill]] = {}
    for r in rows:
        if r.get("currency") == "KRW":
            out.domestic += 1
            continue
        ex = r.get("execution") or {}
        qty = _number(ex.get("filledQuantity"))
        if qty == 0:  # 체결 없이 취소·거부된 주문
            continue
        symbol, side = str(r.get("symbol") or ""), SIDES.get(str(r.get("side")))
        label = f"{str(r.get('orderedAt'))[:10]} {symbol} {r.get('side')}"
        price = _number(ex.get("averageFilledPrice"))
        commission, tax = _number(ex.get("commission")), _number(ex.get("tax"))
        try:
            filled_at = datetime.fromisoformat(str(ex.get("filledAt")))
        except ValueError:
            filled_at = None
        if (
            r.get("currency") != "USD"
            or side is None
            or not SYMBOL.match(symbol)
            or not r.get("orderId")
            or qty is None
            or qty < 0
            or not price
            or price < 0
            or commission is None
            or tax is None
            or filled_at is None
            or filled_at.tzinfo is None
        ):
            out.skipped.append((label, "읽지 못한 값이 있어요 — 앱에서 직접 확인해 주세요"))
            continue
        day = us_trading_day(filled_at)
        if day > through:
            out.skipped.append((label, "거래일이 아직 안 끝났어요 — 다음에 가져와요"))
            continue
        key = KEY_PREFIX + hashlib.sha256(str(r["orderId"]).encode()).hexdigest()[:56]
        ticker = symbol.replace(".", "-")  # 시세(Yahoo) 표기: BRK.B → BRK-B
        fill = ParsedFill(ticker, side, day, 0, price, qty, commission + tax, key)
        picked[key] = (filled_at, fill)
    ordered = sorted(picked.values(), key=lambda p: (p[0], p[1].dedup_key))
    out.fills = [replace(f, seq=i) for i, (_, f) in enumerate(ordered)]
    return out


def fetch_orders(client: TossClient, since: date | None, through: date) -> Orders:
    rows = [row for account in client.accounts() for row in client.closed_orders(account, since)]
    return parse_orders(rows, through)


# ---- 저장 전에 거르기 ----


@dataclass
class ImportPlan:
    new: list[ParsedFill] = field(default_factory=list)
    already: int = 0  # 이미 있는 체결 (토스에서 가져왔거나 같은 거래의 CSV)
    held_back: list[tuple[str, str]] = field(default_factory=list)  # (거래, 사유)


def plan_import(db: Session, fills: Sequence[ParsedFill]) -> ImportPlan:
    """새로 넣을 체결만 고른다. DB는 바꾸지 않는다.

    - CSV로 넣은 거래는 키가 달라 멱등성에 안 걸린다 → 종목·방향·수량으로 알아본다. 파일의 날짜가
      한국 기준일 수 있어 하루 차이까지 본다. 애매하면 넣지 않고 알린다 (두 번 세는 게 더 나쁘다).
    - 스크리너 봇이 가상으로 산 종목은 뺀다 → 실제 체결과 FIFO가 섞이면 양쪽 손익이 다 틀린다.
    """
    plan = ImportPlan()
    paper = set(
        db.scalars(
            select(Decision.ticker).where(
                Decision.context["origin"].as_string() == SCREEN_ORIGIN,
                Decision.user_action == "executed",
            )
        )
    )
    groups: dict[tuple[str, str, date], list[ParsedFill]] = defaultdict(list)
    for f in fills:
        groups[(f.ticker, f.side, f.trade_date)].append(f)
    for (ticker, side, day), members in groups.items():
        near = db.scalars(
            select(Fill).where(
                Fill.ticker == ticker,
                Fill.side == side,
                Fill.trade_date.between(day - ONE_DAY, day + ONE_DAY),
            )
        ).all()
        keys = {f.dedup_key for f in near}
        fresh = [m for m in members if m.dedup_key not in keys]
        plan.already += len(members) - len(fresh)
        if not fresh:
            continue
        csv_qty: dict[date, Decimal] = defaultdict(Decimal)
        for f in near:
            if not is_manual(f) and not f.dedup_key.startswith(KEY_PREFIX):
                csv_qty[f.trade_date] += f.quantity
        label = f"{day} {ticker} {'매수' if side == 'buy' else '매도'}"
        if sum(m.quantity for m in members) in csv_qty.values():
            plan.already += len(fresh)
        elif csv_qty:
            plan.held_back.append((label, "비슷한 날짜에 CSV로 넣은 체결과 수량이 달라요"))
        elif ticker in paper:
            plan.held_back.append((label, "스크리너 봇의 가상 체결이 있는 종목이에요"))
        else:
            plan.new += fresh
    return plan
