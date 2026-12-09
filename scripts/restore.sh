#!/usr/bin/env sh
# scripts/backup.sh 가 만든 백업으로 DB를 되돌린다. 지금 DB 내용은 전부 백업 시점으로 바뀐다.
#   sh scripts/restore.sh data/backups/ggeol-20261210-083000.db.gz --yes    # SQLite(기본)
#   sh scripts/restore.sh data/backups/ggeol-20261029-0830.sql.gz --yes   # Postgres
# --yes 없이 돌리면 뭘 할지만 보여 주고 끝난다. 복원 전에 지금 상태를 한 번 더 백업해 둔다.
set -eu
cd "$(dirname "$0")/.."
dump="${1:-}"
if [ -z "$dump" ] || [ ! -f "$dump" ]; then
  echo "사용법: sh scripts/restore.sh <data/backups/ggeol-*.db.gz | *.sql.gz> --yes" >&2
  ls -1t data/backups/ggeol-*.gz 2>/dev/null | head -5 >&2 || true
  exit 2
fi
echo "복원할 백업: $dump ($(du -h "$dump" | cut -f1), $(date -r "$dump" +%Y-%m-%d\ %H:%M))"
if [ "${2:-}" != "--yes" ]; then
  echo "지금 DB를 이 백업으로 덮어씁니다. 진행하려면 --yes 를 붙이세요."
  exit 0
fi
# 안전 백업보다 먼저 원본을 풀어 둔다 — 안전 백업이 어떤 이유로든 같은 파일을 건드려도 복원 원본은 그대로
src="$(mktemp "${TMPDIR:-/tmp}/ggeol-restore.XXXXXX")"
trap 'rm -f "$src"' EXIT
gunzip -c "$dump" > "$src"
# `a && b`의 a가 실패해도 set -e는 멈추지 않는다 — 안전 백업 없이 덮어쓰지 않게 명시적으로 멈춘다
if ! sh scripts/backup.sh >/dev/null; then
  echo "복원 전 안전 백업에 실패해 멈췄어요 (지금 DB는 그대로). 위 오류를 확인하세요." >&2
  exit 1
fi
echo "복원 전 현재 상태를 data/backups/ 에 백업했어요."
case "$dump" in
  *.db.gz)
    uv run python scripts/sqlite_copy.py restore "$src"
    uv run python -m app.schema  # 옛 백업이면 그 뒤의 마이그레이션을 적용
    ;;
  *.sql.gz)
    docker compose exec -T db psql -U ggeol -q -v ON_ERROR_STOP=1 ggeol < "$src"
    uv run alembic upgrade head
    ;;
  *)
    echo "알 수 없는 백업 형식: $dump (.db.gz 또는 .sql.gz)" >&2
    exit 2
    ;;
esac
echo "복원 완료. 앱을 띄워 /health 와 매매 기록을 확인하세요."
