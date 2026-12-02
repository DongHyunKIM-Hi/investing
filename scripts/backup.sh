#!/usr/bin/env sh
# DB를 data/backups/에 gzip으로 덤프하고 30개만 남긴다. cron 예: 30 8 * * * cd /path/to/investing && sh scripts/backup.sh
# pg_dump를 파이프에 바로 물리면 실패해도 gzip 종료코드만 남아 빈 백업이 "완료"로 찍힌다
# (재현: docker compose stop db 후 실행). 그래서 임시 파일로 받아 검증한 뒤에만 완료로 친다.
set -eu
cd "$(dirname "$0")/.."
mkdir -p data/backups
out="data/backups/ggeol-$(date +%Y%m%d-%H%M).sql.gz"
tmp_sql="$out.sql.tmp"
tmp_gz="$out.tmp"
trap 'rm -f "$tmp_sql" "$tmp_gz"' EXIT

if ! docker compose exec -T db pg_dump -U ggeol --clean --if-exists ggeol > "$tmp_sql"; then
  echo "백업 실패: pg_dump 오류 (DB 컨테이너가 떠 있는지 확인)" >&2
  exit 1
fi
if [ "$(wc -c < "$tmp_sql")" -lt 1024 ]; then
  echo "백업 실패: 덤프가 1KB 미만 — 빈 덤프로 보임 (스키마만 있어도 수 KB는 된다)" >&2
  exit 1
fi
gzip -c "$tmp_sql" > "$tmp_gz"
gzip -t "$tmp_gz"
mv "$tmp_gz" "$out"
ls -1t data/backups/ggeol-*.sql.gz | tail -n +31 | xargs -r rm --
echo "백업 완료: $out ($(du -h "$out" | cut -f1))"
echo "복원: sh scripts/restore.sh $out --yes"
