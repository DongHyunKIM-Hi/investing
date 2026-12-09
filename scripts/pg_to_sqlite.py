"""Postgres → SQLite 데이터 이전 (ADR-0003). 운영 DB를 옮길 때 한 번 쓴다.

모델 정의(app.models)의 테이블을 FK 순서대로 그대로 복사한다 — id도 그대로라 결정·체결·상담 대화의
연결이 바뀌지 않는다. 같은 모델 타입을 거쳐 쓰므로 금액은 Decimal 그대로 TEXT로, 시각은 UTC로,
JSONB는 JSON으로 들어간다. 다 쓴 뒤 양쪽을 다시 읽어 테이블별로 행 단위 비교까지 한다.

  uv run python scripts/pg_to_sqlite.py \
      postgresql+psycopg://ggeol:ggeol@localhost:5433/ggeol data/ggeol.db

대상 파일이 이미 있으면 거부한다 (덮어쓰기 사고 방지). 원본은 읽기만 한다.
"""

import sys
from pathlib import Path

from sqlalchemy import Table, insert, select
from sqlalchemy.engine import Connection

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app.models  # noqa: E402, F401  — 전체 테이블 등록
from app.db import Base, make_engine  # noqa: E402
from app.schema import ensure_schema  # noqa: E402


def rows(conn: Connection, table: Table) -> list[tuple]:
    return [tuple(r) for r in conn.execute(select(table).order_by(*table.primary_key.columns))]


def main(src_url: str, dst: str) -> None:
    if not src_url.startswith("postgresql"):
        sys.exit("원본은 postgresql+psycopg://... 이어야 합니다")
    dst_path = Path(dst) if Path(dst).is_absolute() else ROOT / dst
    if dst_path.exists():
        sys.exit(f"대상 파일이 이미 있습니다: {dst_path} (덮어쓰지 않음)")
    src = make_engine(src_url)
    out = make_engine(f"sqlite:///{dst_path}")
    assert ensure_schema(out) == "created"

    tables = Base.metadata.sorted_tables  # 부모 → 자식 (FK 순서)
    with src.connect() as s, out.connect().execution_options(sqlite_begin="IMMEDIATE") as d:
        with d.begin():
            for t in tables:
                data = [dict(r) for r in s.execute(select(t)).mappings()]
                if data:
                    d.execute(insert(t), data)
                print(f"  {t.name:<16} {len(data):>6}행 복사")
        print("검증: 양쪽을 다시 읽어 행 단위 비교")
        bad = []
        for t in tables:
            a, b = rows(s, t), rows(d, t)
            ok = a == b
            mark = "일치" if ok else "불일치!"
            print(f"  {t.name:<16} 원본 {len(a):>6} · 사본 {len(b):>6}  {mark}")
            if not ok:
                bad.append(t.name)
    src.dispose()
    out.dispose()
    if bad:
        dst_path.unlink(missing_ok=True)
        for extra in ("-wal", "-shm"):
            Path(f"{dst_path}{extra}").unlink(missing_ok=True)
        sys.exit(f"불일치 테이블 {bad} — 사본을 지웠습니다. 운영 DB는 그대로입니다.")
    print(f"완료: {dst_path}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
