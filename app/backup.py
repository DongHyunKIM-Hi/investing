"""SQLite 백업·복원 — 온라인 백업 API로 일관된 사본을 만들고 무결성을 검사한다 (ADR-0003·0004).

파일을 cp로 복사하지 않는 이유: WAL 모드에서는 최근 쓰기가 -wal 파일에 있어 본 파일만 복사하면
빠지고, 앱이 쓰는 중이면 찢어진 사본이 생긴다. 온라인 백업 API는 잠금을 지키며 일관된 스냅샷을
페이지 단위로 복사한다. 복원도 같은 API로 운영 파일 '안으로' 덮어써서 열린 커넥션·-wal 파일과
어긋나지 않게 한다.

설치본은 `ggeol backup`·`ggeol restore`가, 리포 운영은 scripts/backup.sh·restore.sh
(Postgres 겸용)가 쓴다.
"""

import gzip
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy.engine import make_url

KEEP = 30  # 최근 백업 몇 개를 남길지


class BackupError(Exception):
    pass


def sqlite_path(url: str) -> Path:
    parsed = make_url(url)
    if parsed.get_backend_name() != "sqlite" or not parsed.database:
        raise BackupError(f"SQLite DB 파일이 아닙니다 ({parsed.drivername}://…)")
    return Path(parsed.database)  # URL 인코딩(%25 등)을 푼 실제 파일 경로


def check(path: Path, what: str) -> int:
    """무결성 검사 + 결정 건수. 빈 파일·다른 파일이면 BackupError."""
    conn = sqlite3.connect(path)
    try:
        result = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise BackupError(f"{what} 무결성 검사 실패: {result}")
        return conn.execute("select count(*) from decisions").fetchone()[0]
    except sqlite3.DatabaseError as e:  # 테이블 없음·DB 파일이 아님
        raise BackupError(f"{what}가 이 앱의 DB가 아닙니다: {e}") from e
    finally:
        conn.close()


def copy(src: Path, dst: Path) -> None:
    s = sqlite3.connect(src)
    d = sqlite3.connect(dst, timeout=30)
    try:
        s.backup(d)
    finally:
        s.close()
        d.close()


def prune(out_dir: Path, keep: int = KEEP) -> None:
    files = sorted(out_dir.glob("ggeol-*.db.gz"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[keep:]:
        old.unlink()


def _free_name(out_dir: Path, stamp: str) -> Path:
    """같은 초에 두 번 백업해도(예: 백업 직후 복원의 안전 백업) 앞의 파일을 덮지 않게."""
    out = out_dir / f"ggeol-{stamp}.db.gz"
    n = 1
    while out.exists():
        n += 1
        out = out_dir / f"ggeol-{stamp}-{n}.db.gz"
    return out


def backup_to(live: Path, out_dir: Path, now: datetime | None = None) -> tuple[Path, int]:
    """live DB → out_dir/ggeol-YYYYmmdd-HHMMSS.db.gz. 검사를 통과한 사본만 남긴다."""
    if not live.exists():
        raise BackupError(f"DB 파일이 없습니다: {live}")
    out_dir.mkdir(parents=True, exist_ok=True)
    out = _free_name(out_dir, (now or datetime.now()).strftime("%Y%m%d-%H%M%S"))
    raw = out_dir / f".{out.name}.db.tmp"
    gz = out_dir / f".{out.name}.tmp"
    try:
        copy(live, raw)
        n = check(raw, "백업 사본")
        with raw.open("rb") as f, gzip.open(gz, "wb") as g:
            shutil.copyfileobj(f, g)
        gz.replace(out)
    finally:
        raw.unlink(missing_ok=True)
        gz.unlink(missing_ok=True)
    prune(out_dir)
    return out, n


@dataclass(frozen=True)
class Restored:
    decisions: int  # 복원한 결정 건수
    safety: Path | None = None  # 복원 직전 상태 백업 (live가 정상이었을 때)
    set_aside: Path | None = None  # 손상돼 백업할 수 없던 live를 옮겨 둔 곳


def _set_aside(live: Path) -> Path:
    """백업조차 안 되는 live(손상·다른 파일)를 지우지 않고 옆으로 옮긴다. -wal·-shm도 같이."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    moved = live.with_name(f"{live.name}.damaged-{stamp}")
    try:
        for suffix in ("", "-wal", "-shm"):
            src = live.with_name(live.name + suffix)
            if src.exists():
                src.replace(moved.with_name(moved.name + suffix))
    except OSError as e:  # 윈도: 앱이 파일을 열고 있으면 옮길 수 없다
        raise BackupError(
            f"손상된 DB를 옮기지 못했어요 — 앱(ggeol)을 끄고 다시 해 보세요: {e}"
        ) from e
    return moved


def restore_from(backup: Path, live: Path, out_dir: Path) -> Restored:
    """백업(.db.gz 또는 .db) → live. 원본을 먼저 풀어 검사하고, 지금 상태를 안전 백업한 뒤 덮어쓴다.

    지금 DB가 손상돼 백업이 안 되면 — 복원이 가장 필요한 경우 — 막지 않고 옆으로 옮긴 뒤 복원한다.
    """
    if not backup.is_file():
        raise BackupError(f"백업 파일이 없습니다: {backup}")
    with tempfile.TemporaryDirectory(prefix="ggeol-restore-") as tmp:
        raw = Path(tmp) / "restore.db"
        if backup.suffix == ".gz":
            with gzip.open(backup, "rb") as g, raw.open("wb") as f:
                shutil.copyfileobj(g, f)
        else:
            # 파일 복사가 아니라 백업 API로 — 원본 옆 -wal에만 있는 최근 커밋까지 가져온다
            copy(backup, raw)
        n = check(raw, "복원할 백업")
        safety = set_aside = None
        if live.exists():
            try:
                safety = backup_to(live, out_dir)[0]
            except (BackupError, sqlite3.DatabaseError):
                set_aside = _set_aside(live)
        live.parent.mkdir(parents=True, exist_ok=True)
        copy(raw, live)
    return Restored(n, safety, set_aside)
