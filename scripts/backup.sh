#!/usr/bin/env sh
# 운영 DB를 data/backups/에 gzip으로 남기고 30개만 남긴다. cron 예: 30 8 * * * cd /path/to/investing && sh scripts/backup.sh
#   SQLite(기본): 온라인 백업 API로 일관된 사본 → 무결성 검사 → ggeol-*.db.gz  (scripts/sqlite_copy.py)
#   Postgres:     pg_dump → ggeol-*.sql.gz
# 덤프를 파이프에 바로 물리면 실패해도 gzip 종료코드만 남아 빈 백업이 "완료"로 찍힌다
# (재현: docker compose stop db 후 실행). 그래서 임시 파일로 받아 검증한 뒤에만 완료로 친다.
set -eu
cd "$(dirname "$0")/.."
mkdir -p data/backups
# 초까지 — 복원 직전 안전 백업이 같은 분에 만든 백업 파일을 덮어쓰지 않게
stamp=$(date +%Y%m%d-%H%M%S)
url=$(uv run python -c "from app.config import settings; print(settings.database_url)")

case "$url" in
  sqlite*)
    out="data/backups/ggeol-$stamp.db.gz"
    tmp_raw="$out.db.tmp"
    tmp_gz="$out.tmp"
    trap 'rm -f "$tmp_raw" "$tmp_gz"' EXIT
    if ! info=$(uv run python scripts/sqlite_copy.py backup "$tmp_raw"); then
      echo "백업 실패: SQLite 사본 만들기·무결성 검사 오류" >&2
      exit 1
    fi
    pattern="data/backups/ggeol-*.db.gz"
    ;;
  *)
    out="data/backups/ggeol-$stamp.sql.gz"
    tmp_raw="$out.sql.tmp"
    tmp_gz="$out.tmp"
    trap 'rm -f "$tmp_raw" "$tmp_gz"' EXIT
    if ! docker compose exec -T db pg_dump -U ggeol --clean --if-exists ggeol > "$tmp_raw"; then
      echo "백업 실패: pg_dump 오류 (DB 컨테이너가 떠 있는지 확인)" >&2
      exit 1
    fi
    if [ "$(wc -c < "$tmp_raw")" -lt 1024 ]; then
      echo "백업 실패: 덤프가 1KB 미만 — 빈 덤프로 보임 (스키마만 있어도 수 KB는 된다)" >&2
      exit 1
    fi
    info="pg_dump"
    pattern="data/backups/ggeol-*.sql.gz"
    ;;
esac

gzip -c "$tmp_raw" > "$tmp_gz"
gzip -t "$tmp_gz"
mv "$tmp_gz" "$out"
# shellcheck disable=SC2086  # 패턴은 글롭으로 펼쳐야 한다
ls -1t $pattern | tail -n +31 | xargs -r rm --
echo "백업 완료: $out ($(du -h "$out" | cut -f1), $info)"
echo "복원: sh scripts/restore.sh $out --yes"
