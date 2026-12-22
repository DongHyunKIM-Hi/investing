"""`ggeol` 명령 — 설치본의 진입점 (ADR-0004).

  ggeol                     웹 앱 (http://localhost:8000, 브라우저가 열림). 첫 실행이면 설정부터
  ggeol mcp                 Claude Code용 MCP 서버 — 등록: claude mcp add ggeol -- ggeol mcp
  ggeol backup              DB 백업 → <데이터 홈>/data/backups/ (최근 30개 보관)
  ggeol restore FILE --yes  백업으로 되돌리기 (지금 상태를 먼저 백업)
  ggeol toss --setup        토스증권 키를 화면에 안 보이게 입력받아 .env에 저장
  ggeol toss [--yes]        토스증권 체결 내역 가져오기 (조회 전용, --yes 없으면 미리보기)
  ggeol info                데이터 위치·MCP 등록 명령 보기

설정(.env)은 app.config가 import될 때 읽히므로, 첫 실행 설정은 그보다 먼저 만든다 — 그래서
app.config·app.main은 함수 안에서 늦게 import한다. `ggeol mcp`는 표준 출력이 MCP 통신 채널이라
안내는 모두 표준 에러로만 쓴다.
"""

import argparse
import getpass
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import TextIO

from app.paths import HOME_DIR, is_checkout

ENV_TEMPLATE = """\
# 껄무새 탈출 설정 — `ggeol` 첫 실행이 만들었어요. 고친 뒤 다시 실행하면 적용돼요.
# 로그인 비밀번호
APP_PASSWORD='{password}'
# 로그인 세션 서명 키 (건드리지 않아도 돼요)
SESSION_SECRET='{secret}'
# Claude API 키가 있으면 웹에서 대화로 상담해요.
# 없어도 폼이나 Claude Code(ggeol mcp)로 상담할 수 있어요
# ANTHROPIC_API_KEY=
"""


def _valid_password(p: str) -> bool:
    # .env에서 ' 와 \ 는 이스케이프로, ${...} 는 변수로 풀려 입력한 것과 달라지므로 막는다
    return 4 <= len(p) and not any(c in p for c in "'\\$\n")


def ensure_setup(home: Path, ask: Callable[[str], str] | None, err: TextIO, tries: int = 3) -> bool:
    """데이터 홈과 .env를 처음 한 번 만든다. 이미 있으면 아무것도 안 한다(덮어쓰지 않음).

    ask가 있으면 비밀번호를 물어보고(빈 값이면 자동 생성), 없으면 자동 생성해 err로 알려 준다.
    """
    env = home / ".env"
    if env.exists():
        return False
    # 새로 만드는 데이터 홈은 나만 열람 (DB·백업에 매매 기록이 있다). 이미 있던 폴더는 건드리지 않음
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    password = ""
    for _ in range(tries if ask is not None else 0):
        assert ask is not None
        given = ask("로그인 비밀번호를 정해 주세요 (그냥 엔터 = 자동 생성): ").strip()
        if not given or _valid_password(given):
            password = given
            break
        print("4자 이상, 작은따옴표(')·역슬래시(\\)·달러($) 없이 정해 주세요.", file=err)
    generated = not password
    password = password or secrets.token_urlsafe(9)
    # 처음부터 600으로 '없을 때만' 만든다 — 잠깐이라도 남이 읽을 틈이 없고, 웹·MCP 서버가 동시에
    # 처음 떠도 서로의 비밀번호를 덮지 않는다(늦은 쪽은 이미 있는 파일을 그대로 쓴다)
    try:
        fd = os.open(env, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    # 윈도 기본 인코딩(cp1252 등)으로는 한글 주석·비밀번호를 못 쓴다 — 읽는 쪽(config)도 UTF-8
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(ENV_TEMPLATE.format(password=password, secret=secrets.token_urlsafe(32)))
    print(f"처음 실행이라 설정을 만들었어요: {env}", file=err)
    if generated:
        print(f"  로그인 비밀번호: {password}   (바꾸려면 위 파일의 APP_PASSWORD)", file=err)
    return True


def _ask(prompt: str) -> str:
    return getpass.getpass(prompt)


def _interactive() -> bool:
    """비밀번호를 물어도 되나 — 입력과 안내(표준 에러)가 모두 터미널일 때만.

    윈도는 NUL 장치도 isatty()가 True라, stdin만 보면 백그라운드·CI 실행에서 getpass가 없는 콘솔을
    영원히 기다린다 (2026-12-09 CI windows에서 실제로 멈춤). 물을 수 없으면 자동 생성해 알려 준다.
    """
    return sys.stdin.isatty() and sys.stderr.isatty()


def _port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def _open_when_ready(url: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(f"{url}/health", timeout=2)
        except urllib.error.HTTPError:
            pass  # 응답이 왔으면 서버는 떠 있다 (503 = DB 문제는 화면이 알려 줌)
        except OSError:  # 아직 안 뜸
            time.sleep(0.5)
            continue
        webbrowser.open(url)
        return


def serve(host: str, port: int, open_browser: bool) -> int:
    err = sys.stderr
    ensure_setup(HOME_DIR, ask=_ask if _interactive() else None, err=err)
    url = f"http://{'localhost' if host in ('127.0.0.1', '0.0.0.0') else host}:{port}"
    if not _port_free(host, port):
        print(
            f"포트 {port}을(를) 이미 누가 쓰고 있어요. 껄무새 탈출이 이미 켜져 있다면 브라우저에서 "
            f"{url} 을 여세요. 아니면 다른 포트로: ggeol --port {port + 1}",
            file=err,
        )
        return 1
    import uvicorn

    print(f"껄무새 탈출 → {url}   (끄려면 Ctrl+C) · 데이터: {HOME_DIR}", file=err)
    if host == "0.0.0.0":
        lan = _lan_ip()
        print(
            f"  같은 Wi-Fi의 폰에서: http://{lan or '<이 컴퓨터 IP>'}:{port}"
            "   — 암호화되지 않으니 집 네트워크에서만 (밖에서는 README '폰에서 쓰기'의 Tailscale)",
            file=err,
        )
    if open_browser:
        threading.Thread(target=_open_when_ready, args=(url,), daemon=True).start()
    uvicorn.run("app.main:app", host=host, port=port, log_level="info")
    return 0


def _lan_ip() -> str | None:
    """폰에 알려 줄 이 컴퓨터의 내부망 주소. UDP 소켓을 '연결'만 해 보면(패킷은 안 보냄)
    OS가 그 방향으로 쓸 내 주소를 고른다. 네트워크가 없으면 None."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
        except OSError:
            return None
    return None if ip.startswith("127.") else ip


def mcp() -> int:
    ensure_setup(HOME_DIR, ask=None, err=sys.stderr)  # 표준 출력은 MCP 채널 — 안내는 에러로
    from app.mcp_server import main as run

    run()
    return 0


def _live_db() -> Path:
    from app.backup import sqlite_path
    from app.config import settings

    return sqlite_path(settings.database_url)


def backup(out: TextIO | None = None) -> int:
    from app.backup import backup_to

    out = out or sys.stdout

    path, n = backup_to(_live_db(), HOME_DIR / "data" / "backups")
    print(f"백업 완료: {path} (결정 {n}건)", file=out)
    return 0


def restore(file: Path, yes: bool, out: TextIO | None = None) -> int:
    from app.backup import restore_from

    out = out or sys.stdout

    live = _live_db()
    if not yes:
        print(f"{live} 를 {file} 로 덮어써요 (지금 상태는 먼저 백업). 진행하려면 --yes", file=out)
        return 0
    done = restore_from(file, live, HOME_DIR / "data" / "backups")
    from app.schema import ensure_schema

    ensure_schema()  # 옛 백업이면 그 뒤의 마이그레이션을 적용
    if done.safety:
        print(f"복원 전 상태 백업: {done.safety}", file=out)
    if done.set_aside:
        print(f"지금 DB가 손상돼 백업 대신 옆으로 옮겨 뒀어요: {done.set_aside}", file=out)
        print("앱이 켜져 있으면 껐다 다시 켜세요.", file=out)
    print(f"복원 완료: 결정 {done.decisions}건. 앱이 켜져 있으면 새로 고침하세요.", file=out)
    return 0


def save_secrets(env: Path, values: dict[str, str]) -> None:
    """.env의 해당 줄만 바꾸거나 덧붙인다. 파일은 언제나 나만 읽게(600) 둔다.

    옆에 600으로 새로 쓴 뒤 바꿔치기한다 — 쓰다 멈춰도 원래 설정이 남고, 잠깐도 열려 있지 않다.
    """
    lines = env.read_text(encoding="utf-8").splitlines() if env.exists() else []
    kept = [ln for ln in lines if ln.split("=", 1)[0].strip() not in values]
    text = "\n".join([*kept, *(f"{k}={v}" for k, v in values.items())]) + "\n"
    tmp = env.with_name(f".env.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, env)
    finally:
        tmp.unlink(missing_ok=True)


def toss_setup(ask: Callable[[str], str] | None, out: TextIO | None = None) -> int:
    """토스증권 키를 숨김 입력으로 받아 저장하고, 계좌 조회 한 번으로 되는지 확인한다."""
    from app.services.importer.toss import TossClient, TossError

    out = out or sys.stdout
    if ask is None:  # 터미널이 아니면 입력이 화면·기록에 남을 수 있다
        raise TossError("키는 터미널 창에서 직접 입력해 주세요 (화면에 보이지 않아요).")
    values = {}
    for name, label in (("TOSS_CLIENT_ID", "client_id"), ("TOSS_CLIENT_SECRET", "client_secret")):
        value = ask(f"토스증권 {label} (입력해도 안 보여요): ").strip()
        if not re.fullmatch(r"[A-Za-z0-9._~+/=-]{8,}", value):
            raise TossError(
                f"{label} 모양이 이상해요. 토스증권 화면의 복사 버튼으로 다시 넣어 주세요."
            )
        values[name] = value
    env = HOME_DIR / ".env"
    save_secrets(env, values)
    print(f"저장했어요: {env} (나만 읽을 수 있음)", file=out)
    client = TossClient(values["TOSS_CLIENT_ID"], values["TOSS_CLIENT_SECRET"])
    print(f"연결 확인: 계좌 {len(client.accounts())}개. 이제 ggeol toss 로 미리 보세요.", file=out)
    return 0


PREVIEW_ROWS = 20


def toss(since: date | None, yes: bool, out: TextIO | None = None) -> int:
    """토스증권 체결 내역 → 미리보기. --yes면 백업 뒤 저장하고 그 종목을 다시 계산한다."""
    from app.config import settings
    from app.db import SessionLocal
    from app.schema import ensure_schema
    from app.services.importer.pipeline import import_fills
    from app.services.importer.toss import TossClient, completed_through, fetch_orders, plan_import
    from app.services.market.prices import PriceService
    from app.services.recompute import recompute_tickers

    out = out or sys.stdout
    client = TossClient(settings.toss_client_id, settings.toss_client_secret)
    through = completed_through()
    orders = fetch_orders(client, since, through)
    ensure_schema()
    with SessionLocal() as db:
        plan = plan_import(db, orders.fills)
        print(
            f"토스증권 미국 주식 체결 {len(orders.fills)}건 (미국 거래일 {through}까지)", file=out
        )
        print(f"  새 체결 {len(plan.new)}건 · 이미 있음 {plan.already}건", file=out)
        if orders.domestic:
            print(f"  국내 주식 주문 {orders.domestic}건은 다루지 않아요", file=out)
        for label, why in [*plan.held_back, *orders.skipped]:
            print(f"  제외: {label} — {why}", file=out)
        if len(plan.new) > PREVIEW_ROWS:
            print(f"  (최근 {PREVIEW_ROWS}건만 보여요)", file=out)
        for f in plan.new[-PREVIEW_ROWS:]:
            side = "매수" if f.side == "buy" else "매도"
            print(
                f"  {f.trade_date} {f.ticker} {side} {f.quantity.normalize():f}주"
                f" @ ${f.price.normalize():f} · 수수료·세금 ${f.fee.normalize():f}",
                file=out,
            )
        if not plan.new:
            return 0
        if not yes:
            print("저장하려면 --yes 를 붙이세요 (아직 아무것도 바꾸지 않았어요).", file=out)
            return 0
        if settings.database_url.startswith("sqlite"):
            backup(out)
        summary = import_fills(db, plan.new)
        warnings = recompute_tickers(db, summary.tickers, PriceService(db))
        db.commit()
    print(
        f"저장 완료: 체결 {summary.new_fills}건 · 새 결정 {summary.new_decisions}건"
        f" · 상담과 연결 {summary.linked_decisions}건",
        file=out,
    )
    for w in warnings:
        print(f"  ⚠ {w}", file=out)
    return 0


def mcp_command() -> str:
    """Claude Code에 등록할 명령. Claude Code의 PATH가 달라도 되게 절대 경로로.

    같은 설치의 ggeol(파이썬 실행 파일 옆)을 먼저 — PATH에 다른 버전이 있어도 이 설치를 가리키게.
    """
    exe = Path(sys.executable)
    beside = exe.with_name("ggeol.exe" if exe.suffix == ".exe" else "ggeol")
    found = str(beside) if beside.is_file() else shutil.which("ggeol")
    if found:
        return f"{_quote(found)} mcp"
    return f"{_quote(sys.executable)} -m app.cli mcp"


def _quote(path: str) -> str:
    """붙여 넣을 명령 안의 경로 — 'C:\\Users\\John Doe\\…' 처럼 공백이 있어도 한 인자로."""
    return subprocess.list2cmdline([path]) if os.name == "nt" else shlex.quote(path)


def info(out: TextIO | None = None) -> int:
    from app.config import settings

    out = out or sys.stdout

    mode = "리포 실행" if is_checkout() and "GGEOL_HOME" not in os.environ else "설치본"
    print(f"데이터 홈 ({mode}): {HOME_DIR}", file=out)
    print(f"설정 파일: {HOME_DIR / '.env'}", file=out)
    print(f"DB: {settings.database_url}", file=out)
    print(f"Claude Code 연결: claude mcp add ggeol -- {mcp_command()}", file=out)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ggeol", description="껄무새 탈출 — 매매 전 '왜'를 기록하고 내 과거 전적으로 판정"
    )
    p.add_argument("--host", default="127.0.0.1", help="기본 127.0.0.1 (이 컴퓨터에서만 접속)")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않음")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("mcp", help="Claude Code용 MCP 서버 (stdio)")
    sub.add_parser("backup", help="DB 백업 (최근 30개 보관)")
    r = sub.add_parser("restore", help="백업으로 되돌리기")
    r.add_argument("file", type=Path)
    r.add_argument("--yes", action="store_true")
    t = sub.add_parser("toss", help="토스증권 체결 내역 가져오기 (조회 전용)")
    t.add_argument("--since", type=date.fromisoformat, help="YYYY-MM-DD 주문부터 (기본: 전체)")
    t.add_argument("--yes", action="store_true", help="미리보기 대신 저장")
    t.add_argument("--setup", action="store_true", help="키 입력·저장 (화면에 안 보임)")
    sub.add_parser("info", help="데이터 위치·MCP 등록 명령")
    return p


def _utf8_when_piped() -> None:
    """파일·파이프로 보낸 출력은 UTF-8로. 윈도에서 리디렉션하면 cp1252가 돼 한글에서 죽는다.

    터미널(콘솔)은 파이썬이 유니코드로 직접 쓰므로 그대로 둔다.
    """
    for stream in (sys.stdout, sys.stderr):
        if not stream.isatty() and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # pyright: ignore[reportAttributeAccessIssue]


def main(argv: list[str] | None = None) -> int:
    _utf8_when_piped()
    args = build_parser().parse_args(argv)
    from app.backup import BackupError
    from app.services.importer.toss import TossError

    try:
        if args.cmd == "mcp":
            return mcp()
        if args.cmd == "backup":
            return backup()
        if args.cmd == "restore":
            return restore(args.file, args.yes)
        if args.cmd == "toss" and args.setup:
            return toss_setup(_ask if _interactive() else None)
        if args.cmd == "toss":
            return toss(args.since, args.yes)
        if args.cmd == "info":
            return info()
        return serve(args.host, args.port, not args.no_browser)
    except (BackupError, TossError) as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
