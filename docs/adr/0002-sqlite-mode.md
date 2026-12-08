# ADR-0002: SQLite 모드 — 비개발자도 설치 없이 쓰는 로컬 배포판

- 날짜: 2026-12-08 · 상태: **채택**

## 맥락

ADR-0001에서 호스팅 대신 로컬 배포판으로 방향을 정했다. 남은 설치 장벽은 Docker(PostgreSQL)였다.
"개발을 모르는 사람도 쉽게 설치해서 쓰게 하고 싶다"는 요구가 확정됐고, 이 앱의 데이터는
1인 매매 기록 + 시세 캐시(수만 행 수준)라 서버형 DB의 동시성·용량이 필요 없다.

## 검토한 대안

| | A. Postgres 단일 유지 | B. SQLite 모드 추가 (채택) | C. SQLite로 전면 교체 |
|---|---|---|---|
| 설치 장벽 | Docker 필요 — 비개발자 이탈 지점 | **`uv run` 한 줄** (DB 파일 자동 생성) | 동일 |
| 기존 라이브 운영 | 영향 없음 | **영향 없음** (운영 DB는 Postgres 그대로) | 마이그레이션 리스크 |
| pgvector(임베딩 계획) | 유지 | Postgres 쪽에서 유지 | 포기 또는 대안 탐색 |
| 공수 | 0 | 방언 민감 지점 3곳 + 테스트 | + 운영 DB 이전 |

## 결정

**B. `DATABASE_URL=sqlite:///...`를 주면 SQLite로 도는 이중 방언 지원.** 기본은 Postgres 유지.

- 방언 민감 지점 3곳을 이식: ① JSONB → `JSON().with_variant(JSONB, "postgresql")`
  ② 시세 upsert `ON CONFLICT` → 방언별 insert 분기 ③ `/trades` 상태 필터 `->>'...'` → `as_string()`
- **금액은 SQLite에서 TEXT로 저장** (`MoneyType`): SQLite의 NUMERIC은 float(REAL)라
  Decimal이 0.29999…로 변질돼 FIFO 수량 매칭이 어긋날 수 있다. 금액을 SQL에서 비교·정렬하는
  곳이 없으므로 TEXT가 안전하다.
- SQLite 모드는 **첫 실행 때 `create_all`로 스키마를 만든다** — alembic 불사용.
  Postgres는 기존대로 alembic이 관리한다 (`alembic check`로 모델 교체가 무diff임을 확인함).
- 기동 시 PRAGMA: `foreign_keys=ON`(ondelete 동작), `journal_mode=WAL`(cron과 웹 동시 접근).

## 감수하는 트레이드오프

1. **SQLite 설치본에는 스키마 마이그레이션이 없다.** 모델이 바뀌면 `create_all`은 새 테이블만
   만들고 기존 테이블의 새 컬럼은 못 더한다. 배포판 업그레이드 경로가 필요해지는 시점에
   SQLite용 마이그레이션(알렘빅 이중 체인 또는 버전별 스크립트)을 새 ADR로 결정한다.
2. **임베딩(pgvector) 옵션은 SQLite 모드에 없다.** EVALUATION.md §7의 설계는 Postgres 전제 —
   SQLite 설치본은 태그·상황 유사도만 쓴다 (현재 기본값과 동일하므로 당장 기능 차이는 없음).
3. 쓰기 동시성은 DB 전체 잠금(WAL로 완화) — 1인용 전제라 수용. 다중 사용자로 가면 무효.
4. 이중 방언은 테스트 매트릭스 부담 — 방언 민감 지점을 `tests/test_sqlite.py`로 고정해 관리.

## 되돌릴 조건

배포판 수요가 실제로 없거나(설치 사용자 0), 이중 방언 유지비가 테스트 실패로 반복 청구되면
SQLite 모드를 제거하고 Docker 단일 경로로 돌아간다.
