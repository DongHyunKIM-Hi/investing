"""SQLite 운영 DB 백업·복원의 실제 복사 — backup.sh·restore.sh가 부른다 (ADR-0003).

파일을 cp로 복사하지 않는 이유: WAL 모드에서는 최근 쓰기가 -wal 파일에 있어 본 파일만 복사하면
빠지고, 앱·cron이 쓰는 중이면 찢어진 사본이 생긴다. sqlite3의 온라인 백업 API는 잠금을 지키며
일관된 스냅샷을 페이지 단위로 복사한다. 복원도 같은 API로 운영 파일 '안으로' 덮어써서, 열린
커넥션과 -wal 파일이 어긋나지 않게 한다.

  uv run python scripts/sqlite_copy.py backup  <out.db>   # 운영 DB → 사본 (무결성 검사 포함)
  uv run python scripts/sqlite_copy.py restore <in.db>    # 사본 → 운영 DB (사본 무결성 먼저 검사)
"""

import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings  # noqa: E402


def live_path() -> Path:
    url = settings.database_url
    if not url.startswith("sqlite:///"):
        sys.exit(f"SQLite DB가 아닙니다 (DATABASE_URL={url.split('://')[0]}://…)")
    return Path(url.removeprefix("sqlite:///"))


def check(conn: sqlite3.Connection, what: str) -> int:
    result = conn.execute("PRAGMA integrity_check").fetchone()[0]
    if result != "ok":
        sys.exit(f"{what} 무결성 검사 실패: {result}")
    tables = conn.execute("select count(*) from sqlite_master where type='table'").fetchone()[0]
    if tables == 0:
        sys.exit(f"{what}에 테이블이 없습니다 — 빈 DB로 보임")
    return conn.execute("select count(*) from decisions").fetchone()[0]


def copy(src: Path, dst: Path) -> None:
    with sqlite3.connect(src) as s, sqlite3.connect(dst, timeout=30) as d:
        s.backup(d)
    s.close()
    d.close()


def main(cmd: str, other: str) -> None:
    live = live_path()
    if cmd == "backup":
        if not live.exists():
            sys.exit(f"운영 DB 파일이 없습니다: {live}")
        out = Path(other)
        copy(live, out)
        with sqlite3.connect(out) as conn:
            n = check(conn, "백업 사본")
        conn.close()
        print(f"결정 {n}건")
    elif cmd == "restore":
        src = Path(other)
        with sqlite3.connect(src) as conn:
            n = check(conn, "복원할 사본")
        conn.close()
        copy(src, live)
        print(f"결정 {n}건을 {live} 로 복원")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
