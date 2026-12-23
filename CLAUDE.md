# 껄무새 탈출

매매 전에 "왜 사는지·왜 파는지"를 기록하고, 비슷한 과거 내 매매의 승률로 추천/비추천하는 1인용 투자 상담 서비스. 미국 주식만.

## 실행
```bash
uv run fastapi dev app/main.py       # http://localhost:8000 (비밀번호: .env 의 APP_PASSWORD)
docker compose --profile app up -d --build   # 앱을 컨테이너로 (Dockerfile, /health 헬스체크, SQLite는 appdata 볼륨)
docker compose --profile postgres up -d      # 선택: PostgreSQL 16 (localhost:5432) — .env DATABASE_URL을 바꾸고 `uv run python -m app.schema`
```
- **DB는 SQLite 파일 하나**(`data/ggeol.db`, ADR-0003) — 라이브 운영 DB도 이것 (2026-12-09 Postgres에서 이전, 행 단위 검증). 상대 경로는 데이터 홈 기준으로 고정(`config._anchor_sqlite_path`). 스키마는 `app/schema.py`의 `ensure_schema`가 웹·MCP 서버·cron 스크립트 시작 때 관리: 빈 DB는 `create_all` + alembic head 도장, 이후엔 밀린 리비전 자동 적용. 과거 리비전은 Postgres 전용이라 SQLite에 처음부터 돌리지 않음(`env.py`가 막음). Postgres는 선택이며 `alembic upgrade head`(= `python -m app.schema`)로 관리
- 사용자용 안내는 `README.md`, 환경 변수 목록은 `.env.example`. 로그는 `app/logging_setup.py`(stdout + `LOG_FILE` 회전 파일. 스크립트는 `suffix`로 옆 파일에 써서 회전이 겹치지 않음). 기본 비밀값(APP_PASSWORD·SESSION_SECRET)이면 시작 로그와 로그인 화면에 경고
- `.env`에 `ANTHROPIC_API_KEY`가 있으면 대화형 상담, 없으면 폼 + 키워드 태그 추천으로 동작
- **설치본**(ADR-0004): `uv tool install git+https://github.com/DongHyunKIM-Hi/investing` → `ggeol`(웹)·`ggeol mcp`·`ggeol backup`·`ggeol restore`·`ggeol info` (`app/cli.py`). 파일 위치는 `app/paths.py` 하나가 정함 — 패키지 파일(템플릿·정적·지침·`app/migrations/`)은 `PKG_DIR`, 사용자 데이터(.env·DB·업로드·로그·백업)는 `HOME_DIR` = `GGEOL_HOME` → 리포 체크아웃이면 리포 폴더(라이브 운영은 그대로) → 아니면 `~/.ggeol`. 첫 실행 `.env` 생성(비번 묻거나 자동, 600, 덮어쓰지 않음). 백업·복원 로직은 `app/backup.py`(리포 `backup.sh`도 이걸 씀). **새 패키지 파일은 `app/` 안에**, 텍스트 파일 읽기·쓰기는 `encoding="utf-8"` 명시(윈도). CI `package` 잡이 3개 OS에서 설치→첫 실행을 돈다
- Claude Code 상담(MCP): 설치본은 `claude mcp add ggeol -- ggeol mcp`, 리포 안에서는 `.mcp.json` 자동 인식, 밖에서는 `claude mcp add ggeol -- uv --directory <repo> run python -m app.mcp_server`
- IONQ 데모 DB(`ggeol_demo`) 만들기: `scripts/demo_ionq.py` 상단 docstring 참고. `seed`는 DB 이름에 `demo`가 없으면 거부
- 페르소나 데모 DB(`ggeol_demo_persona`, 15종목·2년 반·체결 400건·상담 350건): `scripts/demo_persona.py` docstring 참고. 다섯 가지 매매 습관을 실제 종가 위에 규칙으로 돌린 것이라 엔진·성적표·리포트를 표본 있는 상태로 볼 수 있음

## 검사 (변경 후 항상 실행)
```bash
uv run pytest -q && uv run ruff check app tests && uv run ruff format --check app tests && uv run pyright
```

## 구조
- `app/db.py`·`app/schema.py` — 엔진(SQLite는 WAL·외래키·잠금 대기 30초·레거시 트랜잭션 제어 끄고 SQLAlchemy가 BEGIN — savepoint·DDL 원자성) / 스키마 준비. `scripts/backup.sh`·`restore.sh`는 `DATABASE_URL`로 SQLite(온라인 백업 API — 로직은 `app/backup.py`, `scripts/sqlite_copy.py`가 감쌈)와 Postgres(pg_dump)를 고름. `scripts/pg_to_sqlite.py`는 이전용 1회 도구
- `app/models.py` — Decision(결정: 이유·감정·context·outcome·판정·`action_note`=판정 거스른 이유), ConsultMessage(상담 대화), Fill(체결), LotMatch(FIFO 매칭), PriceBar/PriceCoverage(시세 캐시), JobRun(재계산 마지막 실행 기록, `services/jobs.py`: 화면 버튼·cron 모두 기록, `/health`의 `recompute_stale`과 보유 현황 '마지막 재계산'에 씀)
- `app/books.py` — 장부 분리: 내 거래(`mine`, 실제 체결과 그 상담), 사람의 연습 가상매매(`paper`), 스크리너 봇의 가상 거래(`screen`) — 표시는 `context.origin`, 없으면 mine. 탭은 기록이 있는 장부만 보임. `Decision.book`은 파이썬·SQL 양쪽에서 쓰는 hybrid, `Fill.book`은 결정을 따름(결정 없으면 mine). 유사 전적·패턴(`engine/`)·FIFO·보유·상담 이어가기·CSV 가져오기·주간 회고·태깅이 모두 장부별이고 기본은 `mine`. 화면은 `?book=screen` 탭(`_books.html`, 봇 기록이 있을 때만), API는 `book=`. **결정·체결을 새로 읽는 곳은 어느 장부인지 정할 것** (`tests/test_books.py`)
- `app/taxonomy.py` — 이유·감정 고정 어휘. **key는 유사도 매칭 기준이므로 바꾸지 말 것** (label만 수정 가능)
- `app/services/importer/` — `csv_parser`(CSV·xlsx→ParsedFill, 위쪽 제목 줄 자동 건너뜀), `presets`(증권사별 매핑·헤더 추측), `fifo`, `pipeline`(DB 저장, 같은 날·종목·방향 체결을 Decision 하나로 묶음. 상담 결정과 연결: 같은 날 수동 체결 → 상담일 전후 3일/+1일 순)
- `app/services/importer/meritz.py` — 메리츠증권 Open API 체결 가져오기 (`ggeol meritz [--since] [--yes]`, 기본은 미리보기. 키는 `--setup`이 숨김 입력으로 받아 연결 확인 뒤 `.env`에 600으로 저장). **조회 전용**: `ALLOWED`의 (메서드, 경로) 둘만 전송 — 실계좌 키라 여기에 쓰기 요청을 넣지 말 것. 같은 날 순서는 **접수 시각**(체결 시각은 마지막 체결 시각이라 나눠 체결된 매수가 매도 뒤로 밀림). `plan_import`가 CSV로 넣은 거래(±1일·수량)를 거르고 `mine` 장부만 대조
- `app/services/tagging.py` — 미태깅 결정 조건·건수·다음 카드 (진행 중 상담은 제외). 홈 카드·매매 기록·주간 회고가 같이 씀
- `app/services/cleanup.py` — 정리할 결정 찾기 (순수 함수): 판정 전에 멈춘 상담(1일+), 샀다는데 체결 없음(3일+), 실행/보류 미정(1일+). `/trades/cleanup` 화면, 매매 기록 머리에 건수 링크
- `app/services/manual.py` — 상담 뒤 체결 직접 기록(`dedup_key`가 `manual:`로 시작)·삭제. CSV로 같은 날 체결이 들어오면 수동 체결은 CSV로 대체됨
- `app/services/beast.py` — 야수의 심장(매수 전용 하이리스크 1~2거래일 단타) 모드 (순수 함수): `context.mode="beast"`, 목표가·손절가·기간(1~2일) 없이는 판정 거부(폼·대화 모두), judge에서 `same_mode`로 단타는 단타 전적과만 비교 — 단타 전적 = 단타 모드 상담 + **3일 안에 청산한 매수**(`is_short_hold`, 가져온 실제 매매엔 모드 표시가 없어서). `overstay_days`: 보유 중인 단타가 계획 기간(평일 기준)을 넘기면 `watch`가 high 경고. `POST /consult/beast`(홈 '빠른 기록')는 상담 시작→기록→판정을 한 번에, 이유 태그는 글에서 추정. **종목 추천은 하지 않음** (ROADMAP '하지 않을 것' 유지)
- `app/services/market/` — `provider`(yfinance, 일시 오류 3회 재시도, **종가 확정된 날만** — 미국 동부 16:30 전의 그날 바는 버림. 장중 가격이 캐시에 종가로 굳지 않게), `prices`(DB 캐시), `snapshot`(결정 시점 지표)
- `app/services/outcomes.py` — 결과 지표·계획 준수 여부 (순수 함수)
- `app/services/scorecard.py` — 상담 성적표 (`/backtest` 상단, 순수 함수): 상담 당시 판정(verdict, 고정값) vs 실제 결과·'샀다면' 결과, 판정 적중률, 판정을 따른 비율, Brier. 엔진 백테스트와 달리 '그때 화면에 떴던 판정'을 채점
- `app/services/chart.py` — 결정 전후 종가 흐름 SVG (순수 함수, JS 없음): ▲매수 ▼매도, 목표가·손절가·평단 점선, 결정일 세로선. `chart_data.py`가 캐시 시세·FIFO 짝 체결을 모아 결정 상세·판정 화면에 그림
- `app/services/review.py` — 주간 회고 (순수 함수): 지난 7일 상담·판정 거스른 결정·청산·점검 알림. `weekly.py`가 DB에서 재료를 모아 홈 카드와 `scripts/review.py`(운영 스케줄이 주 1회 부름)가 같이 씀
- `app/services/report.py` — 껄껄껄 리포트: 이유·감정·상황·계획·종목별 성적, 반복 실수 Top 3, 너무 일찍 판 비율 (순수 함수)
- `app/services/recompute.py` — 티커 단위로 FIFO → context → outcome 재계산, `track_skipped`(보류한 상담 결정의 '샀다면' 결과를 `outcome`에 `status: skipped`로 기록)
- `app/services/engine/` — 판정 엔진 (전부 순수 함수): `case`(Decision→Case, 매수·매도, `followed`=추천·비추천을 따랐나), `similarity`(유사 전적 Top-K. 확신도·계획 기간 항목과 시장 국면 척도 `REGIME_SCALES`는 기본 꺼짐), `verdict`(베타 스무딩 승률·판정·패턴), `checks`(매수 계획·매도 위험 신호), `summary`(판정 화면 맨 위 한 줄 결론: 승률 → 나쁜 패턴 → 급한 경고, `verdict_detail.headline`에 고정), `backtest`(엔진 사후 검증)
  - 매도 Case: 판 뒤 20거래일 동안 안 오르면 win, `ret` = -(판 뒤 20일 수익률), `closed_on` = 그 20거래일째(`post_exit_on`). 그래서 매수와 같은 `decide`를 쓴다
- `app/services/position.py` — 보유 lot·평단가·평가 손익 (매도 상담 시작 시 context에 저장)
- `app/services/watch.py` — 보유 종목 계획 점검 (순수 함수): 살 때 남긴 손절가·목표가·기간과 현재가 대조. `holdings.py`가 DB에서 보유 종목을 모아 호출 → `/positions` 화면과 `scripts/recompute.py` 출력이 같이 씀. 시세는 캐시만 쓰고 '시세 갱신' 버튼으로 받음
- `app/services/llm/` — `consult`(Claude 상담: record_decision 도구로 구조화, 매수·매도 도구 따로. 호출마다 토큰·캐시 읽기·지연을 INFO 로그로 남김), `prompts/consult_system.md`·`consult_sell_system.md`(상담 지침), `keywords`(API 키 없을 때 태그 추천)
- `app/services/consult.py` — 상담 시작(`snapshot_context`: 스냅샷, 매도면 보유 현황·살 때 계획. 같은 종목·방향의 판정 전 상담이 있으면 날짜와 상관없이 그걸 이어감. 다른 날 이어갈 때(`/consult/{id}/resume`·대화·폼·상담 시작. 보기만 하는 GET은 안 바꿈) `resume_consult`가 결정일을 오늘로·지표를 새로 찍고 처음 시작일을 `context.started_on`에 남김) → 대화/폼 기록 → `judge`(같은 쪽 과거 결정과 비교, 판정 결과를 verdict_detail에 고정)
- `app/mcp_server.py` — Claude Code용 MCP 서버 (로컬 배포판, `docs/adr/0001`): consult_start→record(판정)→action·record_fill·positions·scorecard·recompute_all 7개 도구. 대화는 사용자의 Claude가 진행하고 DB엔 구조화 기록만 저장. 구현 함수는 Session·PriceService 주입이라 테스트 가능(`test_mcp_db`). **의사 결정 기록은 `docs/adr/`** (맥락→대안→결정→트레이드오프, 사후 수정 금지)
- `app/routers/` + `app/templates/` — FastAPI + Jinja2 + HTMX (JS 프론트엔드 없음). `/trades/{id}` 결정 상세(체결·결과·태그 수정), `trades/_fills.html`은 판정 화면과 상세 화면이 함께 씀. `/trades/export.csv` 결정 전체 내보내기. HTTPException·500은 `error.html`로 렌더
- `app/services/llm/prompts/` — 상담 지침. 화면이 첫 질문("왜 사려고/팔려고 하세요?")을 고정 멘트로 먼저 보여주므로(`consult/_messages.html`) 프롬프트는 그 답부터 받는 전제. 사용자가 한 번에 다 말하면 첫 턴에 기록, 권유·전망 금지, 어긋남은 숫자로 한 번만 짚기
- 운영자 로컬 `data/ops/daily.sh` (리포 밖, **커밋하지 않음** — 우리 라이브 운영용이라 사용자 배포판엔 불필요) — 매일 아침 운영 작업 한 번에: 재계산 → 백업 → (ISO 주 첫 실행이면) 주간 회고·`docs/ops-log.md` 스냅샷 행(`data/.weekly-done`로 주당 1회). 라이브는 launchd `com.ggeol.daily`(08:00, 잠든 사이 놓치면 깨어난 뒤 실행, plist 원본 `data/launchd/`, 로그 `data/logs/daily.log`)가 부름 — 2026-12-09 cron에서 전환
- `scripts/recompute.py` — 화면의 '시세·결과 재계산'과 같은 일을 하는 CLI (보류 건 추적 + 보유 종목 점검 알림 출력). `scripts/backup.sh` — SQLite 사본(`.db.gz`) 또는 pg_dump(`.sql.gz`) → `data/backups/` 30개 보관, `scripts/restore.sh <백업> --yes` — 복원(먼저 현재 상태 백업). `scripts/tune.py` — 유사도 가중치 후보를 백테스트(Brier·추천-비추천 승률 차)로 비교, 반영은 `similarity.WEIGHTS`를 손으로. `sell horizon`은 매도 승패 기준(판 뒤 20거래일 vs 살 때 계획한 기간) 비교

## 규칙
- 계산 로직은 DB 없는 순수 함수로 두고 `tests/`에서 단위 테스트
- 실현 수익률은 실제 체결가·수수료 기준, 기간 비교(SPY 대비·낙폭·매도 후 20일)는 `adj_close` 기준
- 결정 시점 지표는 **전 거래일까지만** 사용 (당일 종가 미반영, 미래 정보 누출 방지). '오늘'은 서버 날짜라 컨테이너는 `TZ=Asia/Seoul`로 띄움 (UTC면 미국 장 마감 뒤에도 그날 종가가 다음 날까지 빠짐)
- 모델 변경 시 `uv run alembic revision --autogenerate -m "..."` 후 생성된 파일 검토 — 리비전은 SQLite(batch 모드)와 Postgres 양쪽에서 돌아야 한다. SQLite에서는 `ensure_schema`가 외래 키를 끈 채 돌리고 커밋 전 `foreign_key_check`(batch의 테이블 재생성 DROP이 ON DELETE로 자식 행을 지우지 않게, `test_table_rebuild_keeps_child_rows`). 적용은 앱·스크립트 시작 시 자동(SQLite). 시각 컬럼은 `UTCDateTime`, 금액은 `Money`, JSON은 `JSONCol`
- 테스트는 기본 SQLite 임시 파일(운영 DB에 못 닿게 conftest가 `DATABASE_URL`부터 바꿈). Postgres로도: `TEST_DATABASE_URL=postgresql+psycopg://ggeol:ggeol@localhost:5432/ggeol_test uv run pytest -q` (CI는 둘 다)
- 등락 색상은 국내 관례: 상승 빨강(`.up`), 하락 파랑(`.down`)
- 금액은 `Decimal`(DB는 `Money`: Postgres `Numeric`, SQLite TEXT), 분석은 pandas float
- 체결(Fill)은 CSV 원본 그대로 저장, 분할 보정은 계산할 때만 (`split_factor`)
- 판정 화면에는 표본 수와 "투자 자문 아님"을 항상 표시
- 유사 전적·패턴은 **판정 시점 이전에 청산된** 매매만 사용 (`Case.resolved_before`), **같은 장부끼리만** (`Case.book`)
- 판정 기준 수익률은 평균이 아닌 중앙값 (테마주 대박 한 건이 평균을 왜곡)
- 상담 대화는 API content 블록 그대로 append-only 저장·재전송 (thinking 블록 수정 금지)

## 계획
최초 설계: `/Users/viva/.claude/plans/scalable-finding-pudding.md`. 이후 고도화 단계와 우선순위는 `ROADMAP.md` (완료 항목 체크 유지)
- [x] 1단계: 기반 + CSV 가져오기 + FIFO + 결과 지표 + 사후 이유 태깅
- [x] 2단계: 매수 전 상담 (Claude 대화 → 태그 추출 → 상황 스냅샷)
- [x] 3단계: 유사 전적 매칭 + 승률·판정 (+ 엔진 백테스트 `/backtest`)
- [x] 4단계: 매도 상담 + 보류 건 추적 + 껄껄껄 리포트 (`/report`)
- [x] 4단계 보완: 체결 직접 기록(CSV 없이 결과 추적), 결정 상세·태그 수정, 기록 필터, 상담 삭제, 재계산 CLI
- [x] 5단계(신뢰 측정, `ROADMAP.md`): 상담 성적표, 주간 회고, 판정 거스른 이유 기록, 결정 상세 미니 차트
- [ ] 6단계(데이터): [x] 정리할 결정 화면 · [x] 분할 뒤 계획가 보정 · [x] 홈 태깅 카드(미태깅 5건+, 저장하면 다음 건) · [ ] 증권사 프리셋(실제 파일 필요) · [ ] 과거 실적일 지표(소스 필요)
- [ ] 7단계(엔진): [x] 임계값 상수화 + `tune.py rules` · [x] 페르소나 데이터로 1차 검증(신호 없음, 기본값 유지) · [x] 매도 기준·확신도·기간·시장 국면 변형 비교(모두 신호 없음, 기본값 유지) · [ ] 실제 데이터 30건 뒤 재검토 · [ ] 임베딩 검색
- [ ] 8단계(운영): [x] 재계산 실행 기록·/health 신선도 · [x] 복원 스크립트 · [x] LLM 토큰·지연 로그 · [x] 로그 파일 분리(`LOG_FILE`) · [x] 매일 작업 launchd 전환(로컬 `data/ops/daily.sh`) · [ ] 시세 공급자 교체(대체 공급자 필요)
- [x] 보유 현황·계획 점검 (`/positions`): 손절 이탈·목표 도달·기간 초과·계획 없음 알림
- [ ] 9단계(사용성): [x] 홈 태깅 카드 · [x] 상담 다른 날 이어가기 · [x] 모바일 레이아웃 점검 · [x] 야수의 심장 최소 버전 + 리포트 비교 섹션 · [ ] 실제 API 키 프롬프트 검증(유료) · [ ] 분봉 공급자 검토(공급자 필요)
- [x] 10단계(로컬 배포판, `docs/adr/0001`~`0004`): [x] MCP 서버 · [x] SQLite 기본·운영 DB(+마이그레이션 경로) · [x] PWA 매니페스트 · [x] 한 줄 설치 패키징(`ggeol`) · [x] 폰 접속 가이드(README, Tailscale Serve)
- [x] 런칭 준비: 프롬프트 개정, Dockerfile·compose app 프로필·/health, 에러 화면, 로그인 실패 지연, 기본 비밀값 경고, 첫 사용 안내, README, 결정 CSV 내보내기, 백업 스크립트

## 알려진 한계
- 주식 분할은 계산 시 체결을 지금 기준으로 보정함(`importer/splits.py`, 분할 이력은 `price_coverage.splits`에 캐시). 상담에서 남긴 목표가·손절가는 DB에 상담 당시 값으로 두고, 보유 현황·차트·계획 준수 판정에서 `split_factor(decided_on)`로 나눠 씀(`outcome.plan_factor`). 판정·상세 화면의 계획 숫자는 당시 값 그대로
- 실적발표일 지표 미구현 (yfinance 과거 실적일 신뢰도 낮음)
- 증권사 프리셋은 `generic`만 있음 — 토스증권 내보내기 형식은 공개 자료로 확인 못 함. 실제 파일을 받으면 `presets.py`에 추가 (그 전까지는 헤더 추측 + 컬럼 맞추기 화면으로 가져옴)
- 메리츠증권 가져오기: 수수료가 응답에 없어 `fee=0`(수익률이 수수료만큼 좋게 보임). 테스트는 가짜 응답(명세 2026-12-07판), 실제 키로는 2026-12-23에 전체 이력 1,092건을 받아 모든 매도가 앞선 매수와 짝 맞는 것까지 확인. 끊긴 연결·호출 한도는 재시도
- 대화형 상담은 가짜 LLM으로만 흐름 검증됨 (실제 API 키로 프롬프트 품질 미검증 — 2026-10-28 기준 `.env`의 키 값이 비어 있음)
- 유사도 가중치·척도(`similarity.py` 상수)와 판정 임계값(`verdict.py` `RECOMMEND_P`·`AGAINST_P`·`AGAINST_MEDIAN`·`PRIOR`)은 직관값 — `scripts/tune.py [buy|sell] [grid|rules]`로 비교해 조정. 페르소나 데모(매수 190건 확정)에서는 가중치·임계값·K·사전분포 어느 변형도 Brier 0.258 안팎, 추천-비추천 승률 차 ±5%로 동전 던지기와 구분 안 됨. 반면 리포트의 집단 통계(이유별 37~54%, 52주 고점 근처 63%, 계획 어김 0%)는 갈리므로, 표본이 적을 때는 유사 Top-K보다 패턴(집단) 쪽이 안정적. 매도는 '이유 중심' 가중치에서 spread +27%지만 추천 3건뿐
- 매도 판정 기준(판 뒤 20일 안 오르면 잘 판 것)과 매도 점검 임계값(5일 -15% 급락, 익절 +5% 미만)은 직관값. 대안인 '살 때 계획한 기간' 기준은 `tune.py sell horizon`으로 비교했으나 CSV 매도에는 계획이 없어 적용 범위가 1/3이고 승패 일치 74~79%, 표본 부족으로 20일 유지 — 실제 데이터로 `/backtest`·`tune.py sell horizon` 재확인 필요
- 보류 건은 '그날 종가에 샀다면'으로 계산 (실제로 살 수 있었던 가격과 다를 수 있음)
- 직접 기록한 체결은 날짜가 CSV와 같아야 대체됨. 날짜를 틀리게 적으면 CSV 가져오기 때 같은 거래가 두 번 잡힐 수 있음 (상세 화면에서 수동 체결을 지우면 됨)
- 계획 준수의 손절 판정은 매수일 종가 기준 최대낙폭으로 근사 (3% 여유). 야수의 심장(1~2일 단타)은 장중 손절 터치를 못 보므로 이 근사가 특히 거칢 — 분봉 공급자가 생기면 재검토
- 보유 현황의 계획은 지금 열린 lot 중 가장 최근 상담 하나만 보여줌. 같은 종목을 여러 번 상담해 샀으면 이전 계획은 무시됨. 평단가는 전체 lot 기준이라 그 상담의 매수가와 다를 수 있음
- 백테스트 화면의 '너무 일찍 판 비율'은 청산 후 20거래일 데이터를 쓰므로 그 시점엔 몰랐던 정보가 섞일 수 있음
- 백테스트는 승패가 확정된 매매만 채점 — 미확정 제외 건수를 화면에 병기하지만, 제외가 많을수록 생존 편향 가능
- SQLite 운영(ADR-0003): 동시 쓰기는 DB 전체 잠금(WAL로 읽기는 안 막힘). 읽은 뒤 쓰는 트랜잭션은 그 사이 다른 쪽이 커밋하면 바로 SQLITE_BUSY로 실패할 수 있음(1인·배치는 아침 한 번이라 수용). 금액은 TEXT 저장(Decimal 보존), 시각은 UTC 저장. pgvector 임베딩 설계(EVALUATION.md §7)는 Postgres 전제라 착수 시 새 ADR. 방언 민감 지점은 `tests/test_sqlite.py`, 스키마·트랜잭션은 `tests/test_schema.py`가 고정. 옛 Postgres 운영 DB는 SQLite와 대조 확인 뒤 컨테이너·볼륨을 삭제(2026-12-09), 마지막 pg_dump `data/backups/ggeol-20261209-184901.sql.gz`만 보존
