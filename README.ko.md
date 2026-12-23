# 껄무새 탈출

[![ci](https://github.com/DongHyunKIM-Hi/investing/actions/workflows/ci.yml/badge.svg)](https://github.com/DongHyunKIM-Hi/investing/actions/workflows/ci.yml)
[![license](https://img.shields.io/github/license/DongHyunKIM-Hi/investing)](LICENSE)

[English](README.md) · **한국어**

**사고팔기 전에 "왜"를 말로 남기게 만들고 — 그 이유·감정·상황이 비슷했던 _내 과거 매매의 승률_로 답하는 앱입니다.**

"그때 살걸, 그때 팔걸"을 반복하는 개인 투자자("껄무새")를 위한 1인용 매매 상담 도구입니다.
종목 전망도, 종목 추천도 하지 않습니다. 답하는 질문은 단 하나 — **"너 예전에 이런 상황에서 어떻게 됐는지"**.
미국 주식만 다루며, 개인 기록 기반 참고 도구일 뿐 투자 자문이 아닙니다.

FastAPI · SQLite(PostgreSQL 선택) · Jinja2 + HTMX (직접 쓴 JS 0줄) · Claude API(선택) — Python 약 5,100줄, 1인 설계·구현·운영.

<p align="center"><img src="docs/screenshots/verdict.png" width="760" alt="매수 판정 화면 — 유사 전적 승률·패턴·계획·비슷했던 과거 매수"></p>

> 스크린샷은 합성 페르소나 데이터(실제 종가 위에 다섯 가지 매매 습관을 규칙으로 돌린 것, `scripts/demo_persona.py`)입니다. 실계좌가 아닙니다.

## 핵심 루프 — 매매 한 건이 지나가는 길

```mermaid
flowchart LR
    A["① 상담<br>사고팔기 전에<br><i>이유 + 계획, 대화 or 폼</i>"] --> B["② 비교<br>내 과거 매매와<br><i>유사 Top-K, 청산 완료만</i>"]
    B --> C["③ 판정<br>추천 / 신중 / 비추천<br><i>내 승률 + 나쁜 패턴</i>"]
    C --> D["④ 실행·기록<br>샀다 / 참았다<br><i>거슬렀으면 이유 한 줄</i>"]
    D --> E["⑤ 추적<br>매일 결과 갱신<br><i>보류 건도 '샀다면'으로</i>"]
    E --> F["⑥ 회고<br>성적표 · 껄껄껄 리포트<br><i>주간 요약</i>"]
    F -. 매매 한 건마다 다음 판정이 정확해진다 .-> B
```

## 기능

### 🔮 매매 전 상담 & 판정
**내가 하는 것** — 왜 사는지(파는지), 목표가·손절가·기간을 Claude 대화 또는 폼으로 남깁니다.
**앱이 주는 것** — *내* 과거 매매 중 가장 비슷한 것들로 판정(위 스크린샷): 승률(신뢰구간 포함)·수익률 중앙값·반복 패턴("추격 매수 4번 중 1번 수익")·계획 경고·한 줄 결론. 매도는 "비슷하게 판 뒤 20거래일에 무슨 일이 있었나"로 판정합니다.

### 🦁 야수의 심장 (하이리스크 단타 모드)
**내가 하는 것** — 1~2거래일 단타로 들어갈 때 스위치를 켭니다.
**앱이 하는 것** — 목표가·손절가·기간(1~2일)을 전부 숫자로 적기 전엔 **판정을 거부**하고(대화·폼 모두), 비교는 **내 단타 전적끼리만** 합니다(스윙 통계와 섞지 않음) — 단타로 기록한 매매와, 표시가 없어도 3일 안에 청산한 실제 매매. 홈의 **빠른 기록**으로 그날 첫 매수 전에 한 번만 적으면, 가져온 그날 매수 체결이 모두 그 기록에 붙습니다. 단타가 계획 기간을 넘겨 장투로 바뀌면 보유 현황 맨 위에 띄웁니다. 종목은 여전히 추천하지 않습니다. 승패가 1~2일에 확정되므로 이 구간 표본은 빨리 쌓입니다.

### 📊 상담 성적표
**내가 하는 것** — 계속 매매하거나, 참습니다.
**앱이 하는 것** — 앱 자신과 나를 채점: 그때 떴던 판정이 실제로 맞았나? 나는 그 판정을 따랐나? 거스른 매매는 어떻게 됐나? Brier 점수 포함, 판정은 상담 당시 값으로 고정 — 지금 엔진으로 다시 채점하지 않습니다. `/backtest`에 시점별 엔진 사후 검증도 있습니다.

<p align="center"><img src="docs/screenshots/scorecard.png" width="720" alt="상담 성적표"></p>

### 😤 껄껄껄 리포트
**내가 하는 것** — 기록을 쌓습니다.
**앱이 주는 것** — 거울: 이유별 승률("뉴스 보고 삼: 37%")·감정별·상황별 승률, 반복 실수 Top 3, 너무 일찍 판 비율, 계획 어긴 매매의 성적(스포일러: 0%).

<p align="center"><img src="docs/screenshots/report.png" width="720" alt="껄껄껄 리포트"></p>

### 나머지 조연들

| 기능 | 내가 하는 것 | 앱이 하는 것 |
|---|---|---|
| **보류 추적** | 상담 뒤 안 사기로 함 | 그날 종가 기준 "샀다면"을 추적 — 참은 것도 같은 잣대로 채점 |
| **보유 현황·계획 점검** | 보유 중 | 살 때 약속한 손절가·목표가·기간과 현재가를 대조, 어긋나면 알림 |
| **CSV 가져오기** | 증권사 체결내역(CSV/xlsx) 업로드 | 컬럼 매핑, 같은 날 체결을 결정으로 묶기, FIFO 매칭, 재업로드 멱등 |
| **메리츠증권 가져오기** | `ggeol meritz` (Open API, 조회 전용) | 미국 주식 체결을 받아 미리보기, `--yes`면 백업 뒤 저장. 이미 CSV로 넣은 거래는 다시 세지 않음 |
| **이유 태깅** | 과거 매매에 "그때 왜"를 붙임 | 판정이 쓰는 표본이 됨. 미태깅 5건+면 홈에서 바로 태깅 카드 |
| **주간 회고** | 없음 — 월요일 cron | 지난 7일: 상담·판정 거스른 결정·청산·점검 알림 (홈 카드 + 메일 스크립트) |
| **정리할 결정** | 상담을 방치함 | 판정 전에 멈춘 상담, 샀다는데 체결 없음, 실행/보류 미정을 한 화면에 |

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
측정 방법 전문 — 지표 정의(BSS·캘리브레이션·티커 블록 부트스트랩 CI), 190건 무신호의 음성 대조군 해석,
실데이터 30건 도달 시의 **사전 등록된 전환 기준** — 은 [`docs/EVALUATION.md`](docs/EVALUATION.md)에 있습니다.

## 구조

```mermaid
flowchart LR
    B[브라우저<br>서버 렌더링 + HTMX] --> R[FastAPI 라우터]
    R --> S[서비스 계층 — 순수 함수<br>FIFO·지표·유사도·판정·성적표·리포트]
    S --> DB[(SQLite 파일 — PostgreSQL 선택<br>결정·체결·대화·시세 캐시)]
    R -. 선택 .-> C[Claude API<br>대화 상담 → 구조화 기록]
    Y[yfinance] -- 일일 시세 --> S
    CRON[cron<br>recompute·backup·review] --> S
```

- 계산 로직은 DB 없는 **순수 함수**로 분리해 단위 테스트 (현재 220+개, CI에서 ruff·pyright·shellcheck + 전체 pytest를 SQLite·PostgreSQL 양쪽으로 두 번)
- 상담 대화는 Claude API content 블록을 **append-only 원본 저장** (thinking 블록 수정 금지), 구조화 출력은 strict 스키마 → Pydantic 재검증 → 오류 재시도 → 폼 폴백의 4단 방어
- API 키가 없으면 폼 입력 + 키워드 태그 추천으로 동작 (LLM 없이 전 기능 사용 가능)

## 시작하기

Docker도, DB 서버도, git도 필요 없습니다 — 데이터베이스는 파일 하나이고, 우리 서버에서 도는 것도 없습니다.

**1. [uv](https://docs.astral.sh/uv/) 설치** (맞는 파이썬도 uv가 알아서 받습니다):

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh                                    # macOS · 리눅스
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"   # 윈도
```

**2. 설치하고 실행** (uv가 PATH에 잡히도록 터미널을 새로 연 뒤):

```bash
uv tool install git+https://github.com/DongHyunKIM-Hi/investing
ggeol            # 브라우저에 http://localhost:8000 이 열립니다
```

처음 실행하면 로그인 비밀번호를 묻고(엔터만 치면 자동 생성), 설정(`.env`)·데이터베이스·백업을 모두 `~/.ggeol`에
둡니다. 위치는 `ggeol info`, 백업·복원은 `ggeol backup` / `ggeol restore 파일 --yes`. 업데이트는
`uv tool upgrade ggeol`, `uv tool uninstall ggeol`은 프로그램만 지우고 데이터는 남깁니다. `ggeol`을 못 찾는다고
나오면 `uv tool update-shell` 후 터미널을 새로 여세요. 결정 배경: [ADR-0004](docs/adr/0004-one-line-install.md).

### 소스에서 실행 (개발)

```bash
cp .env.example .env            # APP_PASSWORD, SESSION_SECRET 반드시 채우기
uv sync
uv run fastapi dev app/main.py  # http://localhost:8000  (또는 uv run ggeol)
```

리포에서 실행하면 데이터는 `~/.ggeol` 대신 리포 폴더(`.env`, `data/ggeol.db`)에 둡니다. 다른 폴더를 쓰려면
`GGEOL_HOME`. 어느 쪽이든 데이터베이스는 첫 실행 때 자동으로 만들어지고, 새 버전이 스키마를 바꾸면 앱이 시작하면서
밀린 마이그레이션을 스스로 적용합니다 — 따로 기억할 마이그레이션 명령이 없습니다. 라이브 운영도 이 경로 그대로
돕니다 ([ADR-0003](docs/adr/0003-sqlite-default.md)).

### 선택: PostgreSQL

```bash
docker compose --profile postgres up -d   # PostgreSQL 16 (localhost:5432)
# .env: DATABASE_URL=postgresql+psycopg://ggeol:ggeol@localhost:5432/ggeol
uv run python -m app.schema               # = alembic upgrade head
uv run fastapi dev app/main.py
```

`.env`(설치본은 `~/.ggeol/.env`)에 `ANTHROPIC_API_KEY`가 있으면 Claude와 대화로 상담하고, 없으면 폼 + 키워드 추천으로 동작합니다 — 아래 Claude Code 상담도 키 없이 됩니다.

표본 있는 화면을 바로 보려면 합성 페르소나 데모를 시드하세요 (`scripts/demo_persona.py` 상단 설명, 15종목·2년 반·체결 400건·상담 350건).

### 첫 사용 흐름
1. **가져오기** — 증권사 해외주식 체결내역(CSV/xlsx)을 올리고 컬럼을 맞춥니다.
2. **이유 태깅** — 과거 매수·매도에 "그때 왜"를 붙입니다. 기억 안 나면 '모름'도 괜찮아요.
3. **매매 상담** — 다음 매매부터 사기 전·팔기 전에 상담을 거칩니다. 판정 뒤 실행/보류를 기록하면 CSV 없이도 결과가 추적됩니다.

## 메리츠증권 체결 내역 가져오기 (조회 전용)

파일을 내려받지 않고 미국 주식 체결을 바로 가져옵니다. **주문은 보내지 않습니다** — 토큰 발급과 해외주식
주문체결내역 조회 외의 요청은 코드가 막습니다. 다만 메리츠 키에는 조회 전용 권한도, 허용 IP 제한도, 모의계좌도
없습니다. 키가 새면 누구든 어디서나 실계좌로 주문할 수 있으니 키 자체를 조심히 다루세요.

1. [메리츠 Open API 포털](https://openapi.imeritz.com)의 **신청현황**에서 키를 발급받습니다.
2. 터미널에서 `ggeol meritz --setup`으로 키를 넣습니다. 입력은 화면에 안 보이고, 연결을 확인한 뒤 이 컴퓨터의
   `.env`에 나만 읽을 수 있게 저장됩니다. 키를 채팅이나 메신저에 붙여 넣지 마세요.
3. `ggeol meritz`로 미리 보고, 맞으면 `ggeol meritz --yes`로 저장합니다. 기간은 `--since 2026-01-01`.
4. 더 쓰지 않으면 포털에서 **키를 폐기**하세요. 바로 막힙니다.

체결일은 미국 거래일 기준이고, 아직 안 끝난 거래일은 다음에 가져옵니다. 메리츠 체결 내역에는 **수수료가 없어**
수익률이 수수료만큼 좋게 나옵니다. 국내 주식과 미국 외 시장은 다루지 않습니다.

## Claude Code에서 상담하기 (MCP — 서버·API 키 불필요)

상담 대화를 **본인 Claude Code 구독**으로 돌리는 로컬 배포판 경로입니다 (결정 배경: [ADR-0001](docs/adr/0001-local-first-distribution.md)).
설치본이면 한 번만 등록하세요 (Claude Code가 PATH에서 `ggeol`을 못 찾으면 `ggeol info`가 전체 경로가 든 같은 줄을 보여 줍니다):

```bash
claude mcp add ggeol -- ggeol mcp
```

소스에서 쓰는 경우 리포 디렉터리에서 Claude Code를 열면 `.mcp.json`이 자동 인식되고, 다른 곳에서는
`claude mcp add ggeol -- uv --directory /path/to/investing run python -m app.mcp_server`.

"TSLA 사고 싶어"라고 말하면 Claude가 `consult_start`로 상담을 열어 이유·계획을 묻고,
`consult_record`로 기록하는 순간 판정이 돌아옵니다. 실행/보류(`consult_action`)·체결(`record_fill`)·
보유 현황·성적표·재계산까지 웹 화면과 **같은 엔진**을 씁니다. 야수의 심장 모드(`beast=True`)도 동일하게 강제됩니다.

주의: 이 경로의 대화 '원본'은 Claude Code에 남고 DB에는 구조화 기록(이유·감정·계획)만 저장됩니다 —
대화 전문을 append-only로 저장하는 웹 상담과 다른 점이고, 판정·성적표는 동일하게 동작합니다.

## 폰에서 쓰기

앱은 컴퓨터에서 돌고, 폰은 브라우저로 열기만 합니다 (컴퓨터가 깨어 있어야 해요). 안전한 순서대로:

**Tailscale — 추천 (어디서든, 암호화, 내 기기끼리만).** 컴퓨터와 폰에 [Tailscale](https://tailscale.com/download)을
설치하고 같은 계정으로 로그인하세요 (개인 사용 무료). 그다음 `ggeol`을 켠 채로:

```bash
tailscale serve --bg 8000   # https://<컴퓨터>.<tailnet>.ts.net → 이 컴퓨터의 127.0.0.1:8000
```

출력된 `https://….ts.net` 주소를 폰에서 열고 로그인한 뒤 '홈 화면에 추가'하면 앱처럼 열립니다.
`ggeol`은 여전히 127.0.0.1에서만 듣고, HTTPS(정식 인증서)는 Tailscale이 맡습니다 (tailnet에 MagicDNS와 HTTPS
인증서가 켜져 있어야 함 — 새 tailnet은 기본으로 켜져 있음). `--bg`라 재부팅해도 유지되고, 확인은 `tailscale serve status`,
끄기는 `tailscale serve off`. 자세한 건 [`tailscale serve` 문서](https://tailscale.com/docs/reference/tailscale-cli/serve).

**같은 Wi-Fi — 간단, 집 네트워크에서만.** `ggeol --host 0.0.0.0`으로 켜면 폰에 입력할 주소(`http://192.168.…:8000`)를
알려 줍니다. 이 연결은 비밀번호까지 암호화되지 않고 같은 네트워크의 누구나 로그인 화면에 닿을 수 있으니, 카페·회사
Wi-Fi에서는 쓰지 마세요.

비추천: 공개 터널(ngrok, Cloudflare Tunnel). 로그인 화면을 인터넷에 내놓게 되는데, 아래 위협 모델은 1인이 인터넷에
노출되지 않은 채 쓰는 것을 전제로 합니다 (CSRF 토큰 없음).

## 매일 돌리기 (선택)

미국 장 마감 뒤 시세를 받아 결과·보류 건 추적을 갱신합니다. 화면의 '시세·결과 재계산' 버튼과 같습니다.

```bash
uv run python scripts/recompute.py              # 전체 (끝나면 오늘 점검할 보유 종목을 출력)
uv run python scripts/review.py                 # 지난 7일 회고: 상담·판정 거스른 결정·청산
uv run python scripts/eval_snapshot.py          # 성적표·백테스트 요약을 운영 로그용 표 행으로
sh scripts/backup.sh                            # DB 사본 → data/backups/ggeol-*.db.gz (실패를 실패로 보고, 30개 보관)
sh scripts/restore.sh data/backups/ggeol-XXXX.db.gz --yes    # 복원 (먼저 현재 상태를 백업함. PostgreSQL이면 .sql.gz)
```
```cron
PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin   # cron 기본 PATH엔 uv가 없다
0 8 * * 2-6  cd /path/to/investing && uv run python scripts/recompute.py >> data/logs/cron-recompute.log 2>&1
30 8 * * *   cd /path/to/investing && sh scripts/backup.sh >> data/logs/cron-backup.log 2>&1
50 8 * * 1   cd /path/to/investing && uv run python scripts/review.py >> data/logs/cron-review.log 2>&1
```

## 컨테이너로 배포

```bash
docker compose --profile app up -d --build      # 앱 + appdata 볼륨의 SQLite (http://localhost:8000, /health)
curl -s localhost:8000/health                   # DB 연결, 마지막 재계산 시각, 사흘 넘게 안 돌았으면 recompute_stale=true
```

**폰에서는** 브라우저로 열고 "홈 화면에 추가"를 누르면 PWA로 설치됩니다 (전체 화면·앱 아이콘. 서비스 워커 없음 — JS 0줄 유지).

앱 로그는 `LOG_FILE`을 주면 회전 파일(5MB×5)에도 쌓이고, recompute·review 스크립트는 옆 파일에 씁니다.
외부 접속이 필요하면 앞에 HTTPS 리버스 프록시(Caddy·nginx)를 두고 `.env`의 비밀값을 바꾸세요.
로그인은 비밀번호 하나짜리 세션 인증으로, 1인용을 전제로 합니다.

### 위협 모델 — 지킨 것과 알고 생략한 것

1인용 셀프호스팅 전제입니다. **지키는 것**: 전 라우트 로그인 필요(공개는 `/login`·`/health`·`/static`뿐),
세션 쿠키 HttpOnly·SameSite=Lax·2주 만료(HTTPS 뒤에서는 `SECURE_COOKIES=true`로 Secure까지),
로그인 실패 1.5초 지연 + IP 경고 로그, 보안 헤더(CSP·nosniff·`frame-ancestors 'none'`·Referrer-Policy),
pico·htmx 벤더링(외부 CDN 의존 0 — 오프라인에서도 동작). **알고 생략한 것**: ① CSRF 토큰 — 쿠키가
SameSite=Lax라 크로스 사이트 POST에 세션이 실리지 않고, CSP `form-action 'self'`가 폼 목적지를 막으며,
사용자가 1명이라 토큰 관리 비용 대비 실익이 없다고 판단. ② CSP `script-src`의 `'unsafe-inline'` 허용 —
인라인 핸들러 3곳과 htmx `hx-on` 때문이며, XSS 1차 방어는 Jinja 자동 이스케이프. ③ HSTS — TLS와 함께
앞단 프록시 책임. **다중 사용자로 바뀌면 ①②는 다시 판단해야 합니다.**

## 한계 (알고 있는 것)

- 엔진 예측력은 미증명 — 합성 데이터에선 무신호였고, 실데이터 30건 전에는 기본값을 바꾸지 않습니다 (위 '정직한 성적표')
- 대화형 상담 프롬프트는 가짜 LLM으로 흐름만 검증됨 (실 API 키 품질 검증은 진행 예정)
- 시세는 yfinance 단일 공급자 (교체용 Provider 프로토콜은 준비됨), 과거 실적발표일 지표는 신뢰할 소스가 없어 미구현
- 보류 건의 "샀다면"은 그날 종가 기준 — 실제 체결 가능가와 다를 수 있음
- 계획 준수의 손절 판정은 종가 기준 최대낙폭으로 근사 (3% 여유) — 일봉이라 장중 손절 터치는 못 보고, 야수의 심장(1~2일 단타)에서 특히 거칢
- 전체 목록은 [`CLAUDE.md`](CLAUDE.md) '알려진 한계', 다음 단계는 [`ROADMAP.md`](ROADMAP.md)

## 개발

```bash
uv run pytest -q && uv run ruff check app tests scripts && uv run ruff format --check app tests scripts && uv run pyright
```

구조와 규칙은 [`CLAUDE.md`](CLAUDE.md), 샘플 데이터는 [`samples/`](samples/), 데모 DB는 `scripts/demo_ionq.py`·`scripts/demo_persona.py` 상단 설명을 보세요.
