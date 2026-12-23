"""메리츠증권 Open API로 미국 주식 체결 내역을 가져온다 (조회 전용).

명세: https://github.com/meritz-securities/open-api (openapi.json, 2026-12-07판).
앱키는 실계좌에 묶여 있고 모의계좌·조회 전용 키·허용 IP 제한이 모두 없다. 그래서 이 클라이언트는
ALLOWED에 있는 (메서드, 경로)만 보낸다 — 주문·정정·환전은 부를 방법이 없다. 쓰기를 추가하지 말 것.

조용히 틀리기 쉬운 규칙 (명세·FAQ):
- 오류도 성공도 본문 rsp_cd로 가른다. 오류는 종류와 무관하게 HTTP 500으로 온다.
- '자료 없음'(5820)이 자료와 함께 올 수 있어, 자료 유무는 data로 본다.
- 다음 페이지 키(tr_cont_key)는 오른쪽 공백까지 그대로 돌려보낸다.
- 주문일자(oder_date)는 미국 거래일이라 우리 체결일(trade_date)과 같다.
- 체결 내역에는 수수료가 없다 → fee=0으로 저장된다 (수익률이 수수료만큼 좋게 보임).
- 접수·체결 시각(oder_exec_ymdh·cntg_ymdh)은 한국 시간이다. 명세에는 시간대가 없지만, 실제 계좌의
  전체 주문에서 접수 시각을 미국 거래일(동부 20시에 넘어감)로 바꾸면 주문일자와 맞는다
  (다음 날로 예약된 1건 제외, 2026-12-23 확인).
- 체결일시(cntg_ymdh)는 마지막 체결 시각이라 순서로 못 쓴다. 나눠 체결된 매수가 그 사이에 낸
  매도보다 뒤로 밀려 '산 적 없이 판' 것이 된다 (실제 계좌에서 확인, 2026-12-23). 순서는 접수 시각.
"""

import re
import time
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta, timezone
from datetime import time as clock_time
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.books import MINE
from app.models import Fill
from app.services.importer.csv_parser import ParsedFill
from app.services.manual import is_manual
from app.services.market.provider import settled_through

BASE_URL = "https://openapi.imeritz.com:9443"
TOKEN_PATH = "/oauth2/token"
ORDER_HISTORY = "/trading/v1/overseas/orders/history"
ALLOWED = frozenset({("POST", TOKEN_PATH), ("GET", ORDER_HISTORY)})

OK_CODES = frozenset({"0000", "5762", "5766", "5820", "5822"})
TOKEN_EXPIRED = frozenset({"EGW00121", "EGW00123"})
RATE_LIMITED = frozenset({"EGW00200", "EGW00201"})
MIN_INTERVAL = 0.12  # 초. 한도는 앱키당 초당 10건(포털) — 여유 있게
MAX_TRIES = 4
MAX_PAGES = 500  # 30건씩 15,000건. 넘으면 연속조회가 꼬인 것으로 본다
ALL_HISTORY = "00000000"  # 조회 시작일에 넣으면 계좌 처음부터

# 한 거래일은 애프터마켓이 끝나는 미국 동부 20시까지. 그 전에 가져오면 부분 체결이 굳는다
DAY_DONE = clock_time(20, 0)
KEY_PREFIX = "meritz:"
US_MARKET = "01"
ONE_DAY = timedelta(days=1)
KST = timezone(timedelta(hours=9))  # 증권사 시각의 시간대. 서머타임이 없어 고정 차이로 충분하다
SIDES = {"1": "sell", "2": "buy"}
SYMBOL = re.compile(r"^[A-Z]{1,5}(?:[./-][A-Z])?$")
HINTS = {
    "0760": "이 앱키에 권한이 없어요. 메리츠 Open API 포털에서 권한을 확인하세요.",
    "EGW00103": "앱키나 시크릿이 맞지 않아요. ggeol meritz --setup 으로 다시 넣어 주세요."
    " 키를 받은 뒤 로그인 ID나 계좌 비밀번호를 바꿨다면 키를 새로 발급받아야 해요.",
}


class MeritzError(RuntimeError):
    """사용자에게 그대로 보여 줄 수 있는 오류 (앱키·토큰은 담지 않는다)."""


class MeritzNetworkError(MeritzError):
    """연결이 끊기거나 응답이 없었다. 조회와 토큰 발급은 다시 보내도 결과가 같아 재시도한다."""


def mac_address() -> str:
    return f"{uuid.getnode():012X}"


class MeritzClient:
    def __init__(
        self,
        app_key: str,
        app_secret: str,
        http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if not app_key or not app_secret:
            raise MeritzError("메리츠 키가 없어요. ggeol meritz --setup 으로 넣어 주세요.")
        self._key, self._secret = app_key, app_secret
        self._http = http or httpx.Client(base_url=BASE_URL, timeout=15)
        self._sleep = sleep
        self._token: str | None = None

    def get(self, path: str, params: Mapping[str, str]) -> dict[str, Any]:
        """조회 1회. 토큰 만료·호출 한도·끊긴 연결은 여기서 다시 시도한다."""
        for attempt in range(1, MAX_TRIES + 1):
            self._sleep(MIN_INTERVAL)
            try:
                headers = {
                    "authorization": f"Bearer {self._access_token()}",
                    "mac_address": mac_address(),
                }
                body = self._send("GET", path, params=dict(params), headers=headers)
            except MeritzNetworkError:  # 전체 기간은 수십 번 조회라 중간에 한 번씩 끊긴다
                if attempt == MAX_TRIES:
                    raise
                self._sleep(1.0 * attempt)
                continue
            code = str(body.get("rsp_cd") or "")
            if code in OK_CODES:
                return body
            if attempt < MAX_TRIES and code in TOKEN_EXPIRED:
                self._token = None
            elif attempt < MAX_TRIES and code in RATE_LIMITED:
                self._sleep(0.5 * attempt)
            else:
                raise MeritzError(_error_text(body))
        raise AssertionError("unreachable")

    def check(self) -> None:
        """키가 살아 있는지 조회 한 번으로 확인한다."""
        day = f"{completed_through():%Y%m%d}"
        self.get(ORDER_HISTORY, {"oder_sta_date": day, "oder_fin_date": day, "cntg_cls_code": "1"})

    def pages(self, path: str, params: Mapping[str, str]) -> list[dict[str, Any]]:
        """연속조회를 끝까지 따라가 모은 행. 끝까지 못 받으면 일부만 돌려주지 않고 오류."""
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        query = dict(params)
        for _ in range(MAX_PAGES):
            body = self.get(path, query)
            rows += body.get("data") or []
            key = body.get("tr_cont_key")
            if str(body.get("tr_cont") or "0") != "1" and body.get("rsp_cd") != "5762":
                return rows
            if not key or key in seen:
                raise MeritzError("다음 페이지를 이어 받지 못했어요. 기간을 줄여 다시 해 보세요.")
            seen.add(key)
            query = {**params, "tr_cont": "1", "tr_cont_key": key}
        raise MeritzError(f"{MAX_PAGES}페이지를 넘어 멈췄어요. 기간을 줄여 다시 해 보세요.")

    def _access_token(self) -> str:
        if self._token is None:
            form = {
                "grant_type": "client_credentials",
                "client_id": self._key,
                "client_secret": self._secret,
                "scope": "login",
            }
            body = self._send("POST", TOKEN_PATH, data=form)
            token = body.get("access_token")
            if not token:
                raise MeritzError(_error_text(body))
            self._token = str(token)
        return self._token

    def _send(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        if (method, path) not in ALLOWED:
            raise MeritzError(f"조회 전용이라 {method} {path} 는 보내지 않아요.")
        try:
            resp = self._http.request(method, path, **kwargs)
        except httpx.HTTPError as e:
            text = f"메리츠 서버에 연결하지 못했어요 ({type(e).__name__})."
            raise MeritzNetworkError(text) from None
        try:
            body = resp.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):  # 방화벽 차단 화면은 HTTP 200에 HTML로 온다
            raise MeritzError(f"메리츠 응답을 읽지 못했어요 (HTTP {resp.status_code}).")
        return body


def _error_text(body: Mapping[str, Any]) -> str:
    code = str(body.get("rsp_cd") or body.get("error_code") or "?")
    detail = " / ".join(
        str(body[k]).strip()
        for k in ("rsp_msg", "rsp_sub_msg", "error_description")
        if str(body.get(k) or "").strip()
    )
    hint = HINTS.get(code)
    return f"메리츠 오류 {code}: {detail or '설명 없음'}" + (f"\n  {hint}" if hint else "")


# ---- 순수 함수: 응답 행 → 체결 ----


@dataclass
class Orders:
    fills: list[ParsedFill] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (주문, 사유)
    unfilled: int = 0  # 미체결·취소·거부 주문 수


def completed_through(now: datetime | None = None) -> date:
    """체결이 더 늘지 않는 마지막 미국 거래일."""
    return settled_through(now or datetime.now(UTC), DAY_DONE)


def ticker_of(code: str) -> str | None:
    """'NVDA.OQ' → 'NVDA', 'BRK.B.NY' → 'BRK-B'(Yahoo 표기). 모르는 모양이면 None."""
    base = code.strip().rpartition(".")[0]
    return re.sub(r"[./]", "-", base) if SYMBOL.match(base) else None


def _number(raw: Any) -> Decimal:
    try:
        value = Decimal(str(raw if raw is not None else "0").strip() or "0")
    except InvalidOperation:
        return Decimal(0)
    return value if value.is_finite() else Decimal(0)


def placed_at(raw: Any) -> datetime | None:
    """주문 접수 시각(한국 시간 'YYYY-MM-DD HH:MM:SS') → 시간대 붙은 값. 비었거나 못 읽으면 None."""
    try:
        return datetime.strptime(str(raw or "").strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
    except ValueError:
        return None


def parse_orders(rows: Iterable[Mapping[str, Any]], through: date) -> Orders:
    """주문체결내역 행 → 체결. 주문 1건(정정·취소는 별도 행)이 체결 1건이 된다.

    나눠 체결된 주문은 평균 단가 한 건으로 온다. through 뒤의 거래일은 아직 체결이 늘 수 있어 뺀다.
    같은 날 순서는 접수 시각 → 주문번호. 매도는 가진 수량만큼만 접수되므로, 접수 순으로 세우면
    그 매도가 파는 주식을 산 주문이 반드시 앞에 온다 (체결 시각으로 세우면 FIFO가 짝을 못 찾는다).
    """
    out = Orders()
    picked: list[tuple[date, str, int, ParsedFill]] = []
    seen: set[str] = set()
    for r in rows:
        code, number = str(r.get("iscd") or ""), str(r.get("oder_no") or "")
        label = f"{r.get('oder_date')} {code} 주문 {number}"
        qty, price = _number(r.get("cntg_dqty")), _number(r.get("cntg_crnc_prc"))
        if qty <= 0:
            out.unfilled += 1
            continue
        if r.get("ovrs_stck_mrkt_tr_cls_code") != US_MARKET or r.get("crcd") != "USD":
            out.skipped.append((label, "미국 주식이 아님"))
            continue
        side, ticker = SIDES.get(str(r.get("seln_byov_clcd"))), ticker_of(code)
        try:
            day = datetime.strptime(str(r.get("oder_date")), "%Y%m%d").date()
        except ValueError:
            day = None
        if side is None or ticker is None or day is None or price <= 0 or not number.isdigit():
            out.skipped.append((label, "종목·구분·날짜·가격 중 읽지 못한 값이 있음"))
            continue
        if day > through:
            out.skipped.append((label, "거래일이 아직 안 끝남 — 다음에 가져오기"))
            continue
        key = f"{KEY_PREFIX}{day:%Y%m%d}:{number}:{ticker}:{side}"
        if key in seen:
            out.skipped.append((label, "같은 주문번호가 두 번 옴 — 직접 확인 필요"))
            continue
        seen.add(key)
        fill = ParsedFill(
            ticker, side, day, 0, price, qty, Decimal(0), key, placed_at(r.get("oder_exec_ymdh"))
        )
        placed = str(r.get("oder_exec_ymdh") or r.get("cntg_ymdh") or "")
        picked.append((day, placed, int(number), fill))
    picked.sort(key=lambda p: p[:3])
    out.fills = [replace(f, seq=i) for i, (_, _, _, f) in enumerate(picked)]
    return out


def fetch_orders(client: MeritzClient, since: date | None, through: date) -> Orders:
    rows = client.pages(
        ORDER_HISTORY,
        {
            "oder_sta_date": f"{since:%Y%m%d}" if since else ALL_HISTORY,
            "oder_fin_date": f"{through:%Y%m%d}",
            "seln_byov_clcd": "0",
            "cntg_cls_code": "1",
        },
    )
    return parse_orders(rows, through)


# ---- 저장 전에 거르기 ----


@dataclass
class ImportPlan:
    new: list[ParsedFill] = field(default_factory=list)
    already: int = 0  # 이미 가져온 체결 (메리츠 또는 같은 거래의 CSV)
    held_back: list[tuple[str, str]] = field(default_factory=list)  # (거래, 사유)


def plan_import(db: Session, fills: Sequence[ParsedFill]) -> ImportPlan:
    """새로 넣을 체결만 고른다. DB는 바꾸지 않는다.

    CSV로 넣은 거래는 키가 달라 멱등성에 안 걸린다 → 종목·방향·수량으로 알아본다. 파일의 날짜가 한국
    기준일 수 있어 하루 차이까지 보되, 같은 날짜끼리 먼저 짝짓는다 (이틀 연속 같은 수량을 산 경우).
    애매하면 넣지 않고 알린다 — 두 번 세는 게 더 나쁘다. 봇의 가상 체결은 다른 장부라 보지 않는다.
    """
    plan = ImportPlan()
    by_symbol: dict[tuple[str, str], dict[date, list[ParsedFill]]] = defaultdict(dict)
    for f in fills:
        by_symbol[(f.ticker, f.side)].setdefault(f.trade_date, []).append(f)
    for (ticker, side), days in by_symbol.items():
        rows = db.scalars(select(Fill).where(Fill.ticker == ticker, Fill.side == side)).all()
        saved = [f for f in rows if f.book == MINE]
        keys = {f.dedup_key for f in saved}
        csv_qty: dict[date, Decimal] = defaultdict(Decimal)
        for f in saved:
            if not is_manual(f) and not f.dedup_key.startswith(KEY_PREFIX):
                csv_qty[f.trade_date] += f.quantity
        spare = {d: q for d, q in csv_qty.items() if d not in days}  # 같은 날 짝이 없는 CSV 날짜
        for day, members in sorted(days.items()):
            fresh = [m for m in members if m.dedup_key not in keys]
            plan.already += len(members) - len(fresh)
            if not fresh:
                continue
            total = sum((m.quantity for m in members), Decimal(0))
            near = {day} if day in csv_qty else {d for d in spare if abs(d - day) <= ONE_DAY}
            if same := next((d for d in sorted(near) if csv_qty[d] == total), None):
                spare.pop(same, None)
                plan.already += len(fresh)
            elif near:
                label = f"{day} {ticker} {'매수' if side == 'buy' else '매도'}"
                plan.held_back.append((label, "비슷한 날짜에 CSV로 넣은 체결과 수량이 달라요"))
            else:
                plan.new += fresh
    plan.new.sort(key=lambda f: f.seq)
    return plan
