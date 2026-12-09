"""설치본(ADR-0004): 데이터 홈 결정, 첫 실행 설정, SQLite 백업·복원, `ggeol` 명령."""

import gzip
import io
import os
import shlex
import sqlite3
import stat
from datetime import datetime
from pathlib import Path

import pytest

from app import backup as bk
from app.cli import _interactive, _lan_ip, build_parser, ensure_setup, main, mcp_command
from app.config import Settings
from app.paths import PKG_DIR, REPO_DIR, data_home, is_checkout

# ── 데이터 홈 ────────────────────────────────────────────────


def test_repo_checkout_keeps_data_in_repo():
    """라이브 운영(리포 실행)은 지금까지처럼 리포 폴더의 .env·data/를 쓴다."""
    assert is_checkout(REPO_DIR)
    assert data_home(env={}) == REPO_DIR


def test_installed_copy_uses_home_folder(tmp_path: Path):
    """설치본은 site-packages 옆에 pyproject.toml이 없다 → ~/.ggeol (패키지 폴더에 쓰지 않음)."""
    site = tmp_path / "site-packages"
    (site / "app").mkdir(parents=True)
    (site / "app" / "__init__.py").touch()
    assert not is_checkout(site)
    assert data_home(env={}, root=site) == Path.home() / ".ggeol"


def test_ggeol_home_overrides(tmp_path: Path):
    assert data_home(env={"GGEOL_HOME": str(tmp_path)}) == tmp_path.resolve()


def test_package_files_live_inside_package():
    """템플릿·정적 파일·상담 지침·마이그레이션이 app/ 안에 있어야 휠에 같이 들어간다."""
    for rel in [
        "templates/base.html",
        "static/app.css",
        "services/llm/prompts/consult_system.md",
        "migrations/env.py",
        "migrations/script.py.mako",
    ]:
        assert (PKG_DIR / rel).is_file(), rel
    assert any((PKG_DIR / "migrations" / "versions").glob("*.py"))


# ── 첫 실행 설정 ─────────────────────────────────────────────


def _settings_from(env: Path) -> Settings:
    return Settings(_env_file=env)  # pyright: ignore[reportCallIssue]


def test_first_run_generates_password(tmp_path: Path):
    home = tmp_path / "home"
    err = io.StringIO()
    assert ensure_setup(home, ask=None, err=err) is True
    env = home / ".env"
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    s = _settings_from(env)
    assert s.insecure_defaults == []  # 기본 비밀값 경고가 뜨지 않는다
    assert f"로그인 비밀번호: {s.app_password}" in err.getvalue()


def test_first_run_asks_until_valid(tmp_path: Path):
    answers = iter(["ab", "it's", "좋은비번1234"])
    err = io.StringIO()
    ensure_setup(tmp_path, ask=lambda _: next(answers), err=err)
    s = _settings_from(tmp_path / ".env")
    assert s.app_password == "좋은비번1234"
    assert "로그인 비밀번호:" not in err.getvalue()  # 직접 정한 비밀번호는 다시 출력하지 않음
    assert err.getvalue().count("4자 이상") == 2


def test_first_run_gives_up_asking_and_generates(tmp_path: Path):
    err = io.StringIO()
    ensure_setup(tmp_path, ask=lambda _: "x", err=err)
    assert len(_settings_from(tmp_path / ".env").app_password) >= 8


class _Stream(io.StringIO):
    def __init__(self, tty: bool):
        super().__init__()
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


@pytest.mark.parametrize(
    ("stdin_tty", "stderr_tty", "expected"),
    [(True, True, True), (True, False, False), (False, True, False), (False, False, False)],
)
def test_asks_only_when_both_ends_are_terminals(
    monkeypatch: pytest.MonkeyPatch, stdin_tty: bool, stderr_tty: bool, expected: bool
):
    """윈도 NUL처럼 stdin만 '터미널'이고 출력이 파일이면 묻지 않는다 (getpass 무한 대기 방지)."""
    monkeypatch.setattr("sys.stdin", _Stream(stdin_tty))
    monkeypatch.setattr("sys.stderr", _Stream(stderr_tty))
    assert _interactive() is expected


def test_existing_env_is_never_overwritten(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text("APP_PASSWORD=mine\n")
    assert ensure_setup(tmp_path, ask=None, err=io.StringIO()) is False
    assert env.read_text() == "APP_PASSWORD=mine\n"


# ── 백업·복원 ────────────────────────────────────────────────


def _make_db(path: Path, decisions: int) -> Path:
    conn = sqlite3.connect(path)
    conn.execute("create table decisions (id integer primary key)")
    conn.executemany("insert into decisions values (?)", [(i,) for i in range(decisions)])
    conn.commit()
    conn.close()
    return path


def _count(path: Path) -> int:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("select count(*) from decisions").fetchone()[0]
    finally:
        conn.close()


def test_backup_then_restore_round_trip(tmp_path: Path):
    live = _make_db(tmp_path / "live.db", 3)
    out = tmp_path / "backups"
    path, n = bk.backup_to(live, out, now=datetime(2026, 12, 9, 20, 0, 0))
    assert (path.name, n) == ("ggeol-20261209-200000.db.gz", 3)
    assert [p.name for p in out.iterdir()] == [path.name]  # 임시 파일이 남지 않는다
    with gzip.open(path) as g:
        assert g.read(16) == b"SQLite format 3\x00"

    conn = sqlite3.connect(live)
    conn.execute("delete from decisions")
    conn.commit()
    conn.close()

    done = bk.restore_from(path, live, out)
    assert done.decisions == 3 and _count(live) == 3 and done.set_aside is None
    assert done.safety is not None and done.safety != path  # 복원 직전 상태(0건)도 백업됐다
    raw = tmp_path / "safety.db"
    raw.write_bytes(gzip.decompress(done.safety.read_bytes()))
    assert bk.check(raw, "안전 백업") == 0


def test_backups_in_the_same_second_do_not_overwrite(tmp_path: Path):
    live = _make_db(tmp_path / "live.db", 1)
    at = datetime(2026, 12, 9, 20, 0, 0)
    first = bk.backup_to(live, tmp_path / "b", now=at)[0]
    second = bk.backup_to(live, tmp_path / "b", now=at)[0]
    assert first != second and first.exists() and second.exists()


def test_damaged_live_db_is_set_aside_not_blocking_restore(tmp_path: Path):
    """복원이 가장 필요한 순간(지금 DB 손상)에 안전 백업 실패로 막히지 않는다 — 지우지도 않는다."""
    src = _make_db(tmp_path / "src.db", 5)
    live = tmp_path / "ggeol.db"
    live.write_bytes(b"SQLite format 3\x00" + b"\xff" * 4000)  # 머리만 남은 손상 파일
    done = bk.restore_from(src, live, tmp_path / "backups")
    assert (done.decisions, done.safety, _count(live)) == (5, None, 5)
    assert done.set_aside is not None and done.set_aside.read_bytes().endswith(b"\xff" * 10)


def test_restore_from_plain_db_includes_uncheckpointed_wal(tmp_path: Path):
    """.db 파일을 그대로 복사하면 옆 -wal에만 있는 최근 커밋이 빠진다 — 백업 API로 읽어야 한다."""
    src = tmp_path / "src.db"
    writer = sqlite3.connect(src)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute("create table decisions (id integer primary key)")
    writer.executemany("insert into decisions values (?)", [(i,) for i in range(10)])
    writer.commit()  # 커밋은 -wal에만 있다 (연결이 열려 있어 체크포인트 안 됨)
    try:
        done = bk.restore_from(src, tmp_path / "live.db", tmp_path / "backups")
    finally:
        writer.close()
    assert done.decisions == 10 and _count(tmp_path / "live.db") == 10


def test_restore_rejects_foreign_file_before_touching_live(tmp_path: Path):
    live = _make_db(tmp_path / "live.db", 2)
    bad = tmp_path / "notes.db.gz"
    bad.write_bytes(gzip.compress(b"not a database"))
    with pytest.raises(bk.BackupError):
        bk.restore_from(bad, live, tmp_path / "backups")
    assert _count(live) == 2
    assert not (tmp_path / "backups").exists()  # 안전 백업도 만들지 않음 — 아무것도 안 바뀜


def test_restore_into_missing_live_db(tmp_path: Path):
    src = _make_db(tmp_path / "src.db", 4)
    live = tmp_path / "new" / "ggeol.db"
    done = bk.restore_from(src, live, tmp_path / "backups")
    assert (done.safety, done.decisions, _count(live)) == (None, 4, 4)


def test_prune_keeps_newest(tmp_path: Path):
    for i in range(bk.KEEP + 3):
        p = tmp_path / f"ggeol-{i:03}.db.gz"
        p.touch()
        os.utime(p, (1_000_000 + i, 1_000_000 + i))
    bk.prune(tmp_path)
    left = sorted(p.name for p in tmp_path.iterdir())
    assert len(left) == bk.KEEP and left[0] == "ggeol-003.db.gz"


def test_backup_refuses_postgres_url():
    with pytest.raises(bk.BackupError, match="SQLite"):
        bk.sqlite_path("postgresql+psycopg://u:p@localhost/db")


# ── ggeol 명령 ───────────────────────────────────────────────


def test_lan_ip_is_a_private_address_or_none():
    ip = _lan_ip()
    assert ip is None or (ip.count(".") == 3 and not ip.startswith("127."))


def test_parser_defaults_to_local_only():
    args = build_parser().parse_args([])
    assert (args.cmd, args.host, args.port) == (None, "127.0.0.1", 8000)


def test_restore_without_yes_changes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    assert main(["restore", str(tmp_path / "x.db.gz")]) == 0
    assert "--yes" in capsys.readouterr().out


def test_info_prints_mcp_command(capsys: pytest.CaptureFixture[str]):
    assert main(["info"]) == 0
    line = next(x for x in capsys.readouterr().out.splitlines() if "claude mcp add" in x)
    cmd = shlex.split(line.split(": ", 1)[1])
    assert cmd[:4] == ["claude", "mcp", "add", "ggeol"] and cmd[4] == "--"
    assert Path(cmd[5]).is_file() and cmd[6:] in (["mcp"], ["-m", "app.cli", "mcp"])


def test_mcp_command_quotes_paths_with_spaces(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("sys.executable", "/Users/John Doe/.local/ggeol/bin/python")
    monkeypatch.setattr("shutil.which", lambda _: None)
    assert shlex.split(mcp_command()) == [
        "/Users/John Doe/.local/ggeol/bin/python",
        "-m",
        "app.cli",
        "mcp",
    ]


@pytest.mark.parametrize("bad", ["ab${HOME}cd", "it's", "back\\slash", "abc"])
def test_password_that_env_file_would_alter_is_refused(tmp_path: Path, bad: str):
    answers = iter([bad, "fine-pass"])
    ensure_setup(tmp_path, ask=lambda _: next(answers), err=io.StringIO())
    assert _settings_from(tmp_path / ".env").app_password == "fine-pass"


def test_new_data_home_is_private(tmp_path: Path):
    ensure_setup(tmp_path / "new-home", ask=None, err=io.StringIO())
    assert stat.S_IMODE((tmp_path / "new-home").stat().st_mode) == 0o700
