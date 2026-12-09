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
from datetime import datetime
from pathlib import Path

KEEP = 30  # 최근 백업 몇 개를 남길지


class BackupError(Exception):
    pass


def sqlite_path(url: str) -> Path:
    if not url.startswith("sqlite:///"):
        raise BackupError(f"SQLite DB가 아닙니다 ({url.split('://')[0]}://…)")
    return Path(url.removeprefix("sqlite:///"))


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


def backup_to(live: Path, out_dir: Path, now: datetime | None = None) -> tuple[Path, int]:
    """live DB → out_dir/ggeol-YYYYmmdd-HHMMSS.db.gz. 검사를 통과한 사본만 남긴다."""
    if not live.exists():
        raise BackupError(f"DB 파일이 없습니다: {live}")
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    out = out_dir / f"ggeol-{stamp}.db.gz"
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


def restore_from(backup: Path, live: Path, out_dir: Path) -> tuple[Path | None, int]:
    """백업(.db.gz 또는 .db) → live. 원본을 먼저 풀어 검사하고, 지금 상태를 안전 백업한 뒤 덮어쓴다.

    반환: (안전 백업 파일 — live가 없었으면 None, 복원한 결정 건수)
    """
    if not backup.is_file():
        raise BackupError(f"백업 파일이 없습니다: {backup}")
    with tempfile.TemporaryDirectory(prefix="ggeol-restore-") as tmp:
        raw = Path(tmp) / "restore.db"
        if backup.suffix == ".gz":
            with gzip.open(backup, "rb") as g, raw.open("wb") as f:
                shutil.copyfileobj(g, f)
        else:
            shutil.copyfile(backup, raw)
        n = check(raw, "복원할 백업")
        safety = backup_to(live, out_dir)[0] if live.exists() else None
        live.parent.mkdir(parents=True, exist_ok=True)
        copy(raw, live)
    return safety, n
