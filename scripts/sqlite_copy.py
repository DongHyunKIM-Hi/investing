"""SQLite 운영 DB 백업·복원의 실제 복사 — backup.sh·restore.sh가 부른다 (ADR-0003).

복사·검사 자체는 app/backup.py (설치본의 `ggeol backup`과 같은 코드). 여기서는 셸 스크립트가
쓰는 형태(사본 파일 하나 ↔ 운영 DB)로만 감싼다.

  uv run python scripts/sqlite_copy.py backup  <out.db>   # 운영 DB → 사본 (무결성 검사 포함)
  uv run python scripts/sqlite_copy.py restore <in.db>    # 사본 → 운영 DB (사본 무결성 먼저 검사)
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.backup import BackupError, check, copy, sqlite_path  # noqa: E402
from app.config import settings  # noqa: E402


def main(cmd: str, other: str) -> None:
    live = sqlite_path(settings.database_url)
    if cmd == "backup":
        if not live.exists():
            raise BackupError(f"운영 DB 파일이 없습니다: {live}")
        out = Path(other)
        copy(live, out)
        print(f"결정 {check(out, '백업 사본')}건")
    elif cmd == "restore":
        src = Path(other)
        n = check(src, "복원할 사본")
        copy(src, live)
        print(f"결정 {n}건을 {live} 로 복원")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    try:
        main(sys.argv[1], sys.argv[2])
    except BackupError as e:
        sys.exit(str(e))
