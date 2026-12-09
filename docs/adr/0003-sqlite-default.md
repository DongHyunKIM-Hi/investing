# ADR-0003: SQLite를 기본·운영 DB로 — Postgres는 선택

- 날짜: 2026-12-09 · 상태: **채택** · ADR-0002의 "기본은 Postgres 유지"와 "SQLite 설치본은 마이그레이션 없음"을 대체

## 맥락

ADR-0002는 SQLite를 **선택 모드**로 넣고 기본·운영 DB는 Postgres로 남겼다. 라이브 가상매매 DB를 옮기는
위험을 피하려는 판단이었다. 하루 뒤 사용자가 "우리도 Postgres 말고 SQLite로 진행하자"고 결정했다.
근거는 셋이다.

1. **배포판과 운영이 다른 DB를 쓰면 배포판이 덜 검증된다.** 비개발자가 설치할 경로(SQLite)를 개발자인
   우리가 매일 쓰지 않으면, 그 경로의 버그는 사용자가 먼저 밟는다. 실제로 이번 전환 작업에서 ADR-0002
   SQLite 모드의 버그 둘이 나왔다 (아래 '전환하며 고친 것').
2. **Docker가 운영 장애 원인이었다.** 12-03~06 DB 컨테이너가 사라졌고, 다른 프로젝트 컨테이너가 5432를
   점유해 5433 우회가 필요했고, 맥이 잠들면 Docker도 cron도 멈췄다. 1인 기록 도구에 DB 서버 프로세스는
   관리 대상만 늘린다.
3. 데이터 규모가 작다: 결정 36건, 체결 31건, 시세 5,882행. 파일 하나(약 0.5MB)면 충분하다.

## 검토한 대안

| | A. ADR-0002 유지 (Postgres 기본) | B. SQLite 기본 + Postgres 선택 (채택) | C. Postgres 코드 완전 제거 |
|---|---|---|---|
| 운영 = 배포판 경로 | 아님 | **같음** | 같음 |
| Docker 의존 | 운영에 필요 | **없음** (선택) | 없음 |
| 스키마 마이그레이션 | SQLite 없음 | **SQLite도 alembic으로** (아래) | SQLite만 |
| 되돌리기 | – | `.env` 한 줄 + `docker compose start` | 코드 복구 필요 |
| 유지비 | 이중 방언 | 이중 방언 (CI가 양쪽 테스트) | 단일 방언 |

C는 B2B·호스팅으로 갈 때(ADR-0001이 열어 둔 길) 다시 Postgres가 필요하고, 방언 분기는 3곳뿐이라
제거로 얻는 게 적다.

## 결정

**B. 기본 `DATABASE_URL=sqlite:///data/ggeol.db`, 운영 DB도 SQLite로 이전. Postgres는 선택으로 유지.**

- **스키마 관리 (`app/schema.py`의 `ensure_schema`)**: 웹·MCP 서버·cron 스크립트가 시작할 때 부른다.
  빈 DB는 모델(`create_all`)로 만들고 alembic head로 도장 → 이후 모델이 바뀌면 새 리비전을 자동 적용.
  과거 리비전은 Postgres 전용 타입(JSONB)·NUMERIC 금액이라 SQLite에 처음부터 돌리지 않는다
  (금액 컬럼이 REAL 친화성을 얻으면 Decimal이 float로 변질). ADR-0002 설치본(도장 없음)은 당시 head
  (`1d2b297007b0`)로 도장을 찍고 이어받는다. env.py는 SQLite에 batch 모드를 켠다 — **앞으로의 리비전은
  양쪽에서 돌아야 한다**. 쓰기 잠금(`BEGIN IMMEDIATE`) 안에서 하므로 웹·MCP 서버가 동시에 처음 떠도 안전.
- **트랜잭션**: sqlite3 드라이버의 레거시 트랜잭션 제어를 끄고 SQLAlchemy가 BEGIN을 낸다
  (SQLAlchemy 문서의 권장 레시피). 레거시 모드에선 DDL이 문장마다 확정되고 savepoint 롤백이 안 먹는다
  — 마이그레이션 원자성과 테스트 격리가 여기에 기댄다. 잠금 대기 30초.
- **운영 데이터 이전** (`scripts/pg_to_sqlite.py`): 모델 테이블을 FK 순서·id 그대로 복사하고 양쪽을 다시
  읽어 테이블별 행 단위로 비교. 2026-12-09 실행: 7개 테이블 전부 일치. 주간 평가 스냅샷과 주요 화면 10개의
  HTML도 양쪽에서 똑같이 나옴을 확인한 뒤 `.env`를 바꿨다. 직전 pg_dump
  (`data/backups/ggeol-20261209-184901.sql.gz`)와 Postgres 볼륨(`investing_pgdata`)은 남겨 둔다.
- **백업·복원**: SQLite는 온라인 백업 API로 일관된 사본(WAL 반영) → 무결성 검사 → `ggeol-*.db.gz`.
  cron 명령은 그대로(`sh scripts/backup.sh`), DB 종류는 스크립트가 `DATABASE_URL`로 고른다.
- **테스트**: 기본 SQLite(운영과 같은 방언), CI는 Postgres로 한 번 더. 앱 전역 엔진도 테스트 중엔 임시
  파일을 보게 해 운영 DB에 닿을 길을 없앴다.

## 전환하며 고친 것 (ADR-0002 SQLite 모드의 잠복 버그)

1. **시각이 naive로 읽힘**: SQLite는 시간대를 버리고 저장해, `/health`·보유 현황의 재계산 신선도 계산이
   `TypeError`(naive − aware)로 터졌다 (`/health`는 503 "db unavailable"로 보였을 것). → `UTCDateTime`
   타입이 UTC로 저장하고 읽을 때 UTC를 붙인다.
2. **MCP 서버만 쓰는 설치본에 테이블이 없음**: 스키마 생성이 웹 앱 import에만 있었다. → 모든 진입점이
   `ensure_schema`를 부른다.
3. (양쪽 공통) **같은 분에 백업·복원하면 복원 원본이 덮어써짐**: 백업 파일명이 분 단위라, 복원 직전의 안전
   백업이 복원하려던 파일을 덮었다. → 초 단위 파일명 + 복원 원본을 먼저 풀어 둔다.

## 감수하는 트레이드오프

1. **동시 쓰기는 DB 전체 잠금** (WAL로 읽기는 안 막힘). 읽은 뒤 쓰는 트랜잭션은 그 사이 다른 쪽이 커밋하면
   기다리지 않고 바로 실패할 수 있다(SQLITE_BUSY). 1인용이고 cron은 아침 8시라 수용 — 재계산은 다음 날 다시
   돈다. 다중 사용자로 가면 무효(Postgres로).
2. **pgvector 임베딩 설계(EVALUATION.md §7)는 Postgres 전제**. SQLite 운영에서는 임베딩을 JSON/BLOB로
   저장하고 파이썬에서 코사인 계산(수백 건이면 충분)하는 방식으로 다시 설계해야 한다 — 구현 착수 시 새 ADR.
3. 앞으로의 alembic 리비전은 SQLite batch 모드와 Postgres 양쪽에서 돌아야 한다. 자동 생성 결과를 검토할 때
   이 점을 본다 (CI가 양쪽 테스트를 돌리지만 마이그레이션 자체는 테스트하지 않음 —
   `tests/test_schema.py`가 batch 컬럼 추가 경로를 고정).

## 되돌릴 조건과 방법

다중 사용자·호스팅으로 가거나 잠금 경합이 실제로 반복되면 Postgres로 돌아간다. 방법: `docker compose
--profile postgres up -d` → `uv run python -m app.schema` → 데이터는 같은 모델 기반 복사로 역이전
(`pg_to_sqlite.py`의 반대 방향은 필요해지면 작성) → `.env`의 `DATABASE_URL` 교체.
