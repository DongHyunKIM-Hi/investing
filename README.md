# 껄무새 탈출 — Escape the "Shoulda" Parrot

[![ci](https://github.com/DongHyunKIM-Hi/investing/actions/workflows/ci.yml/badge.svg)](https://github.com/DongHyunKIM-Hi/investing/actions/workflows/ci.yml)
[![license](https://img.shields.io/github/license/DongHyunKIM-Hi/investing)](LICENSE)

**English** · [한국어](README.ko.md)

A single-user trade-counseling tool for the retail investor stuck in the "I should have bought… I should have sold…" loop
(in Korean slang, a *ggeolmusae* — the "shoulda parrot").
**Before** you buy or sell, you put your reasons and plan into words, and the app answers with a recommend / against verdict
based on the **win rate of your own past trades** that had similar reasons, emotions, and market context.
It is not a stock forecast — it is the statistics of "what happened the last times *you* did this."
US stocks only. A personal, record-based reference tool — not investment advice.

FastAPI · PostgreSQL · Jinja2 + HTMX (zero hand-written JS) · Claude API (optional) — ~5,100 lines of Python, designed, built, and operated by one person.

<p align="center"><img src="docs/screenshots/verdict.png" width="760" alt="Buy verdict screen — win rate of similar past trades, patterns, plan, and the most similar past buys"></p>
<table><tr>
<td><img src="docs/screenshots/scorecard.png" alt="Consult scorecard — verdict hit rate, follow rate, Brier score"></td>
<td><img src="docs/screenshots/report.png" alt="Regret report — top 3 repeated mistakes, sold-too-early ratio, win rate by reason"></td>
</tr></table>

> Screenshots show synthetic persona data (five trading habits replayed as rules over real closing prices — `scripts/demo_persona.py`). Not a real account. The web UI is currently in Korean.

## What it does

- **Pre-buy consult** — record why you're buying plus target price, stop-loss, and horizon, via conversation (Claude) or a form → Top-K win rate of similar past buys → recommend / caution / against / not enough data
- **Pre-sell consult** — record why you're selling, compared against the plan you made when buying → how similar past sells played out over the next 20 trading days
- **Skipped-trade tracking** — trades you held back from are recorded too, so "was holding back the right call?" is graded by the same yardstick
- **Regret report** — win rates by reason, emotion, and market situation; top 3 repeated mistakes; sold-too-early ratio
- **Consult scorecard** — did the verdict shown at consult time turn out right, and did you follow it (+ engine backtest at `/backtest`)
- **Positions & plan check** — current price vs. the stop-loss / target / horizon you set when buying, with alerts when they diverge
- Idempotent CSV/xlsx fill import (safe to re-upload), FIFO matching, weekly review, decision-cleanup screen

## Why you can trust the numbers — four look-ahead guards

The most common reason a backtest looks good is that information "you didn't know at the time" leaks in.
This project blocks look-ahead in code and pins every guard with unit tests.

| Guard | What it enforces | Code |
|---|---|---|
| Only settled trades compared | Similar-trade matching and patterns use only trades **closed before the verdict date** | [`engine/case.py` `resolved_before`](app/services/engine/case.py) |
| Sell outcomes settle late | A sell's win/loss is finalized only **after** 20 trading days have passed (`post_exit_on`) | [`engine/case.py`](app/services/engine/case.py) |
| Strict previous-day inequality | Decision-time indicators never see the decision day's close — `index < on` | [`market/snapshot.py`](app/services/market/snapshot.py) |
| Frozen verdicts are graded | The scorecard grades the verdict that was actually shown at consult time (a frozen value) — never re-judged with today's engine | [`scorecard.py`](app/services/scorecard.py) |

Extensions of the same principle: the verdict's benchmark return is the **median**, not the mean (one meme-stock jackpot distorts an average);
realized returns use actual fill prices and fees; horizon comparisons use adjusted close; fills are stored exactly as imported, with stock splits adjusted only at computation time.

## The honest scorecard — the engine is not yet distinguishable from a coin flip

Comparing **every variant** of similarity weights, verdict thresholds, K, and priors on 190 settled synthetic-persona buys:

- Brier ≈ 0.258 (0.25 = coin flip), recommend-vs-against win-rate spread within ±5% — **no signal**
- Rule-generated entries are unrelated to their outcomes, so this is close to the expected result — which is why the **defaults were left unchanged and the numbers were recorded** (`ROADMAP.md` stage 7, `scripts/tune.py`)
- Group statistics, by contrast, separate clearly (37–54% win rate by reason, 0% for plan-breaking trades) — with small samples, patterns are more stable than Top-K matching
- **Live on real data since 2026-12-02** ([`docs/ops-log.md`](docs/ops-log.md), no backdated entries — commit timestamps are the evidence). The engine will be re-validated with the same tools once 30 real buys have settled

Every verdict screen always shows the sample size and a "not investment advice" notice.

## Architecture

```mermaid
flowchart LR
    B[Browser<br>server-rendered + HTMX] --> R[FastAPI routers]
    R --> S[Service layer — pure functions<br>FIFO · indicators · similarity · verdict · scorecard · report]
    S --> DB[(PostgreSQL<br>decisions · fills · conversations · price cache)]
    R -. optional .-> C[Claude API<br>conversational consult → structured record]
    Y[yfinance] -- daily prices --> S
    CRON[cron<br>recompute · backup · review] --> S
```

- Computation lives in **pure functions** with no DB access, covered by unit tests (130+ today; CI runs ruff, pyright, pytest, shellcheck)
- Consult conversations store Claude API content blocks **append-only, verbatim** (thinking blocks are never modified); structured output has a four-layer defense: strict schema → Pydantic re-validation → retry on error → form fallback
- Without an API key the app runs on form input + keyword tag suggestions (every feature works without an LLM)

## Getting started

```bash
cp .env.example .env            # set APP_PASSWORD and SESSION_SECRET — required
docker compose up -d            # PostgreSQL 16
uv sync
uv run alembic upgrade head
uv run fastapi dev app/main.py  # http://localhost:8000
```

With `ANTHROPIC_API_KEY` in `.env` you consult through a Claude conversation; without it, the app uses forms + keyword suggestions.

To see the screens with real sample sizes right away, seed the synthetic persona demo (see the docstring at the top of `scripts/demo_persona.py` — 15 tickers, 2.5 years, 400 fills, 350 consults).

### First-use flow
1. **Import** — upload your broker's overseas-stock fill history (CSV/xlsx) and map the columns. Fills on the same day, same ticker, same side are grouped into one decision.
2. **Tag reasons** — attach "why, at the time" to past buys and sells. If you can't remember, "unknown" is fine.
3. **Consult** — from your next trade on, consult before buying or selling. After the verdict, choose "bought it / passed"; if you bought, enter the fill price and quantity on the spot and the outcome is tracked without any CSV. Uploading a CSV later replaces and links the manual fills automatically.

## Daily operation (optional)

After the US market closes, fetch prices and refresh outcomes and skipped-trade tracking. Same as the "recompute prices & outcomes" button in the UI.

```bash
uv run python scripts/recompute.py              # everything (prints today's positions to check when done)
uv run python scripts/review.py                 # last 7 days: consults, verdict-defying decisions, exits
uv run python scripts/eval_snapshot.py          # scorecard + backtest summary as a markdown row for the ops log
sh scripts/backup.sh                            # DB dump → data/backups/ (failures reported as failures, keeps 30)
sh scripts/restore.sh data/backups/ggeol-XXXX.sql.gz --yes   # restore (backs up current state first)
```
```cron
PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin   # cron's default PATH has neither docker nor uv
0 8 * * 2-6  cd /path/to/investing && uv run python scripts/recompute.py >> data/logs/cron-recompute.log 2>&1
30 8 * * *   cd /path/to/investing && sh scripts/backup.sh >> data/logs/cron-backup.log 2>&1
50 8 * * 1   cd /path/to/investing && uv run python scripts/review.py >> data/logs/cron-review.log 2>&1
```

## Deploying as a container

```bash
docker compose --profile app up -d --build      # db + app (http://localhost:8000, /health)
curl -s localhost:8000/health                   # DB connectivity, last recompute time, recompute_stale=true after 3+ idle days
```

With `LOG_FILE` set, app logs also go to a rotating file (5MB×5); the recompute and review scripts write to sibling files.
For external access, put an HTTPS reverse proxy (Caddy, nginx) in front and change the secrets in `.env`.
Login is single-password session auth, built on the assumption of a single user.

## Known limitations

- The engine's predictive power is unproven — no signal on synthetic data, and defaults stay untouched until 30 real-data samples (see "The honest scorecard" above)
- The conversational consult prompt has only been flow-tested with a fake LLM (quality validation with a real API key is planned)
- Prices come from a single provider, yfinance (a swap-ready Provider protocol exists); past earnings-date indicators are unimplemented for lack of a reliable source
- "What if I had bought" for skipped trades uses that day's close — which may differ from an actually attainable price
- Stop-loss compliance is approximated by close-based maximum drawdown (with a 3% tolerance)
- Full list in [`CLAUDE.md`](CLAUDE.md) under '알려진 한계'; next steps in [`ROADMAP.md`](ROADMAP.md) (both currently in Korean, like the web UI)

## Development

```bash
uv run pytest -q && uv run ruff check app tests scripts && uv run ruff format --check app tests scripts && uv run pyright
```

Structure and rules are in [`CLAUDE.md`](CLAUDE.md), sample data in [`samples/`](samples/), and demo DBs in the docstrings of `scripts/demo_ionq.py` and `scripts/demo_persona.py`.
