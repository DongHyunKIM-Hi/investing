# 껄무새 탈출

[![ci](https://github.com/DongHyunKIM-Hi/investing/actions/workflows/ci.yml/badge.svg)](https://github.com/DongHyunKIM-Hi/investing/actions/workflows/ci.yml)
[![license](https://img.shields.io/github/license/DongHyunKIM-Hi/investing)](LICENSE)

[English](README.md) · **한국어**

"그때 살걸, 그때 팔걸"을 반복하는 개인 투자자를 위한 1인용 매매 상담 도구입니다.
사고팔기 **전에** 이유와 계획을 말로 남기면, 그 이유·감정·시장 상황이 비슷했던 **내 과거 매매의 승률**로
추천·비추천을 돌려받습니다. 종목 전망이 아니라 "너 예전에 이런 상황에서 어떻게 됐는지"의 통계입니다.
미국 주식만 다루며, 개인 기록 기반 참고 도구일 뿐 투자 자문이 아닙니다.

FastAPI · PostgreSQL · Jinja2 + HTMX (직접 쓴 JS 0줄) · Claude API(선택) — Python 약 5,100줄, 1인 설계·구현·운영.

<p align="center"><img src="docs/screenshots/verdict.png" width="760" alt="매수 판정 화면 — 유사 전적 승률·패턴·계획·비슷했던 과거 매수"></p>
<table><tr>
<td><img src="docs/screenshots/scorecard.png" alt="상담 성적표 — 판정 적중률·따른 비율·Brier"></td>
<td><img src="docs/screenshots/report.png" alt="껄껄껄 리포트 — 반복 실수 Top 3·너무 일찍 판 비율·이유별 승률"></td>
</tr></table>

> 스크린샷은 합성 페르소나 데이터(실제 종가 위에 다섯 가지 매매 습관을 규칙으로 돌린 것, `scripts/demo_persona.py`)입니다. 실계좌가 아닙니다.

## 무엇을 하나

- **매수 전 상담** — 왜 사는지, 목표가·손절가·기간을 대화(Claude) 또는 폼으로 기록 → 비슷한 과거 매수 Top-K 승률 → 추천 / 신중 / 비추천 / 데이터 부족
- **매도 전 상담** — 왜 파는지, 살 때 계획과 비교 → 비슷하게 팔았을 때 판 뒤 20일 흐름
- **보류 추적** — 안 산 것·안 판 것도 기록해 "참은 게 잘한 건지"를 같은 잣대로 채점
- **껄껄껄 리포트** — 이유별·감정별·상황별 승률, 반복 실수 Top 3, 너무 일찍 판 비율
- **상담 성적표** — 상담 때 떴던 판정이 실제로 맞았는지, 내가 그 판정을 따랐는지 (+ 엔진 사후 검증 `/backtest`)
- **보유 현황** — 살 때 남긴 손절가·목표가·기간과 현재가 대조, 어긋나면 알림
- CSV/xlsx 체결내역 멱등 가져오기(재업로드 안전), FIFO 매칭, 주간 회고, 정리할 결정 화면

## 왜 믿을 수 있게 만들었나 — 미래 정보 차단 4중 장치

백테스트가 좋아 보이는 가장 흔한 이유는 "그때는 몰랐던 정보"가 섞이는 것입니다.
이 프로젝트는 룩어헤드(look-ahead)를 코드에서 강제로 막고 전부 단위 테스트로 고정했습니다.

| 장치 | 내용 | 코드 |
|---|---|---|
| 청산 완료만 비교 | 유사 전적·패턴은 **판정 시점 이전에 청산된** 매매만 사용 | [`engine/case.py` `resolved_before`](app/services/engine/case.py) |
| 매도 승패 확정일 | 매도의 승패는 판 뒤 20거래일이 **지난 뒤에만** 확정 (`post_exit_on`) | [`engine/case.py`](app/services/engine/case.py) |
| 전 거래일 엄격 부등호 | 결정 시점 지표는 당일 종가를 모르는 상태 — `index < on` | [`market/snapshot.py`](app/services/market/snapshot.py) |
| 당시 판정 고정 채점 | 성적표는 상담 당시 화면에 떴던 판정(고정값)을 채점 — 지금 엔진으로 재판정하지 않음 | [`scorecard.py`](app/services/scorecard.py) |

같은 원칙의 연장: 판정 기준 수익률은 평균이 아닌 **중앙값**(테마주 대박 한 건이 평균을 왜곡),
실현 수익률은 실제 체결가·수수료 기준, 기간 비교는 수정종가 기준, 체결 원본은 그대로 저장하고 분할은 계산 시에만 보정.

## 정직한 성적표 — 엔진은 아직 동전 던지기와 구분되지 않는다

합성 페르소나 매수 190건(확정)으로 유사도 가중치·판정 임계값·K·사전분포의 **모든 변형**을 비교한 결과:

- Brier 0.258 안팎 (0.25 = 동전 던지기), 추천-비추천 승률 차 ±5% — **무신호**
- 규칙으로 생성한 진입은 청산 결과와 무관하므로 예정된 결과에 가깝고, 그래서 **기본값을 바꾸지 않고 수치와 함께 기록**했습니다 (`ROADMAP.md` 7단계, `scripts/tune.py`)
- 반면 집단 통계(이유별 37~54%, 계획 어긴 매매 승률 0% 등)는 뚜렷하게 갈립니다 — 표본이 적을 때는 Top-K보다 패턴 쪽이 안정적
- **2026-12-02부터 실데이터 라이브 운영 중** ([`docs/ops-log.md`](docs/ops-log.md), 소급 입력 금지 — 커밋 시각이 증거). 매수 확정 30건에 도달하면 같은 도구로 재검증합니다

판정 화면에는 표본 수와 "투자 자문 아님"을 항상 표시합니다.

## 구조

```mermaid
flowchart LR
    B[브라우저<br>서버 렌더링 + HTMX] --> R[FastAPI 라우터]
    R --> S[서비스 계층 — 순수 함수<br>FIFO·지표·유사도·판정·성적표·리포트]
    S --> DB[(PostgreSQL<br>결정·체결·대화·시세 캐시)]
    R -. 선택 .-> C[Claude API<br>대화 상담 → 구조화 기록]
    Y[yfinance] -- 일일 시세 --> S
    CRON[cron<br>recompute·backup·review] --> S
```

- 계산 로직은 DB 없는 **순수 함수**로 분리해 단위 테스트 (현재 130+개, CI에서 ruff·pyright·pytest·shellcheck)
- 상담 대화는 Claude API content 블록을 **append-only 원본 저장** (thinking 블록 수정 금지), 구조화 출력은 strict 스키마 → Pydantic 재검증 → 오류 재시도 → 폼 폴백의 4단 방어
- API 키가 없으면 폼 입력 + 키워드 태그 추천으로 동작 (LLM 없이 전 기능 사용 가능)

## 시작하기

```bash
cp .env.example .env            # APP_PASSWORD, SESSION_SECRET 반드시 채우기
docker compose up -d            # PostgreSQL 16
uv sync
uv run alembic upgrade head
uv run fastapi dev app/main.py  # http://localhost:8000
```

`.env`에 `ANTHROPIC_API_KEY`가 있으면 Claude와 대화로 상담하고, 없으면 폼 + 키워드 추천으로 동작합니다.

표본 있는 화면을 바로 보려면 합성 페르소나 데모를 시드하세요 (`scripts/demo_persona.py` 상단 설명, 15종목·2년 반·체결 400건·상담 350건).

### 첫 사용 흐름
1. **가져오기** — 증권사 해외주식 체결내역(CSV/xlsx)을 올리고 컬럼을 맞춥니다. 같은 날·같은 종목·같은 방향 체결은 결정 1건으로 묶입니다.
2. **이유 태깅** — 과거 매수·매도에 "그때 왜"를 붙입니다. 기억 안 나면 '모름'으로 두어도 됩니다.
3. **매매 상담** — 다음 매매부터 사기 전·팔기 전에 상담을 거칩니다. 판정 뒤 '샀어요/안 살래요'를 고르고, 샀으면 체결가·수량을 바로 적으면 CSV 없이도 결과가 추적됩니다. 나중에 CSV를 올리면 자동으로 대체·연결됩니다.

## 매일 돌리기 (선택)

미국 장 마감 뒤 시세를 받아 결과·보류 건 추적을 갱신합니다. 화면의 '시세·결과 재계산' 버튼과 같습니다.

```bash
uv run python scripts/recompute.py              # 전체 (끝나면 오늘 점검할 보유 종목을 출력)
uv run python scripts/review.py                 # 지난 7일 회고: 상담·판정 거스른 결정·청산
uv run python scripts/eval_snapshot.py          # 성적표·백테스트 요약을 운영 로그용 표 행으로
sh scripts/backup.sh                            # DB 덤프 → data/backups/ (실패를 실패로 보고, 30개 보관)
sh scripts/restore.sh data/backups/ggeol-XXXX.sql.gz --yes   # 복원 (먼저 현재 상태를 백업함)
```
```cron
PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin   # cron 기본 PATH엔 docker·uv가 없다
0 8 * * 2-6  cd /path/to/investing && uv run python scripts/recompute.py >> data/logs/cron-recompute.log 2>&1
30 8 * * *   cd /path/to/investing && sh scripts/backup.sh >> data/logs/cron-backup.log 2>&1
50 8 * * 1   cd /path/to/investing && uv run python scripts/review.py >> data/logs/cron-review.log 2>&1
```

## 컨테이너로 배포

```bash
docker compose --profile app up -d --build      # db + app (http://localhost:8000, /health)
curl -s localhost:8000/health                   # DB 연결, 마지막 재계산 시각, 사흘 넘게 안 돌았으면 recompute_stale=true
```

앱 로그는 `LOG_FILE`을 주면 회전 파일(5MB×5)에도 쌓이고, recompute·review 스크립트는 옆 파일에 씁니다.
외부 접속이 필요하면 앞에 HTTPS 리버스 프록시(Caddy·nginx)를 두고 `.env`의 비밀값을 바꾸세요.
로그인은 비밀번호 하나짜리 세션 인증으로, 1인용을 전제로 합니다.

## 한계 (알고 있는 것)

- 엔진 예측력은 미증명 — 합성 데이터에선 무신호였고, 실데이터 30건 전에는 기본값을 바꾸지 않습니다 (위 '정직한 성적표')
- 대화형 상담 프롬프트는 가짜 LLM으로 흐름만 검증됨 (실 API 키 품질 검증은 진행 예정)
- 시세는 yfinance 단일 공급자 (교체용 Provider 프로토콜은 준비됨), 과거 실적발표일 지표는 신뢰할 소스가 없어 미구현
- 보류 건의 "샀다면"은 그날 종가 기준 — 실제 체결 가능가와 다를 수 있음
- 계획 준수의 손절 판정은 종가 기준 최대낙폭으로 근사 (3% 여유)
- 전체 목록은 [`CLAUDE.md`](CLAUDE.md) '알려진 한계', 다음 단계는 [`ROADMAP.md`](ROADMAP.md)

## 개발

```bash
uv run pytest -q && uv run ruff check app tests scripts && uv run ruff format --check app tests scripts && uv run pyright
```

구조와 규칙은 [`CLAUDE.md`](CLAUDE.md), 샘플 데이터는 [`samples/`](samples/), 데모 DB는 `scripts/demo_ionq.py`·`scripts/demo_persona.py` 상단 설명을 보세요.
