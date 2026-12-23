# 껄무새 탈출 — Escape the "Shoulda" Parrot

[![ci](https://github.com/DongHyunKIM-Hi/investing/actions/workflows/ci.yml/badge.svg)](https://github.com/DongHyunKIM-Hi/investing/actions/workflows/ci.yml)
[![license](https://img.shields.io/github/license/DongHyunKIM-Hi/investing)](LICENSE)

**English** · [한국어](README.ko.md)

**Before every trade, this app makes you say *why* — then answers with the win rate of your own past trades that looked just like this one.**

It's a single-user trade-counseling tool for the retail investor stuck in the "I should have bought… I should have sold…" loop (in Korean slang, a *ggeolmusae* — the "shoulda parrot"). It never forecasts stocks and never picks tickers. It only answers one question: *"What happened the last times __you__ did this?"* US stocks only. A personal, record-based reference tool — not investment advice.

FastAPI · SQLite (PostgreSQL optional) · Jinja2 + HTMX (zero hand-written JS) · Claude API (optional) — ~5,100 lines of Python, designed, built, and operated by one person.

<p align="center"><img src="docs/screenshots/verdict.png" width="760" alt="Buy verdict screen — win rate of similar past trades, patterns, plan, and the most similar past buys"></p>

> Screenshots show synthetic persona data (five trading habits replayed as rules over real closing prices — `scripts/demo_persona.py`). Not a real account. The web UI is currently in Korean.

## The loop — what one trade looks like

```mermaid
flowchart LR
    A["① Consult<br>BEFORE trading<br><i>why + plan, chat or form</i>"] --> B["② Compare<br>with my own past<br><i>Top-K similar, settled only</i>"]
    B --> C["③ Verdict<br>recommend / caution / against<br><i>my win rate + bad patterns</i>"]
    C --> D["④ Act & record<br>bought / held back<br><i>defied it? say why</i>"]
    D --> E["⑤ Track<br>outcomes daily<br><i>skipped trades too</i>"]
    E --> F["⑥ Review<br>scorecard · regret report<br><i>weekly recap</i>"]
    F -. every trade sharpens the next verdict .-> B
```

Every step feeds the next: the more you consult, the more precisely the app can say *"you've been here before — it went badly."*

## Features

### 🔮 Pre-trade consult & verdict
**You say** why you're buying (or selling), your target, stop-loss, and horizon — in a Claude conversation or a plain form.
**You get** a verdict backed by *your own* most similar past trades (screenshot above): win rate with confidence interval, median return, repeated bad patterns ("you've chased momentum 4 times — 1 win"), plan warnings, and a one-line conclusion. Sells are judged by what happened in the 20 trading days *after* similar past sells.

### 🦁 Beast-Heart mode (high-risk day trades)
**You flip a switch** when entering a high-risk 1–2 day trade.
**The app refuses to judge** until target price, stop-loss, *and* horizon (1–2 days) are all written down as numbers — chat and form alike — and compares the trade **only against your own day trades** — those recorded in this mode plus real trades you closed within 3 days — never mixing them with swing-trade statistics. A **quick record** on the home screen takes one entry before the day's first buy; every buy fill imported for that day attaches to it. When a day trade outlives its plan and turns into a long hold, the positions screen puts it at the top. It still never picks tickers for you; outcomes settle in days, so this sample grows fast.

### 📊 Consult scorecard
**You keep trading** (or holding back).
**The app grades itself and you**: was the verdict shown at the time actually right? Did you follow it? How did the trades where you defied it turn out? Brier score included, verdicts frozen at consult time — never re-graded with today's engine. Plus a point-in-time engine backtest at `/backtest`.

<p align="center"><img src="docs/screenshots/scorecard.png" width="720" alt="Scorecard screen"></p>

### 😤 Regret report
**You accumulate history.**
**You get the mirror**: win rate by reason ("bought on news: 37%"), by emotion, by market situation; your top 3 repeated mistakes; how often you sell too early; how trades that broke the plan performed (spoiler: 0%).

<p align="center"><img src="docs/screenshots/report.png" width="720" alt="Regret report screen"></p>

### And the supporting cast

| Feature | What you do | What the app does |
|---|---|---|
| **Skipped-trade tracking** | Decide *not* to buy after a consult | Tracks "what if you had bought" at that day's close — holding back gets graded by the same yardstick |
| **Positions & plan check** | Hold positions | Checks current price against the stop/target/horizon you promised at buy time; flags drift |
| **CSV import** | Upload broker fill history (CSV/xlsx) | Maps columns, groups same-day fills into decisions, FIFO-matches buys to sells, idempotent on re-upload |
| **Meritz Securities import** | `ggeol meritz` (Open API, read-only) | Previews US stock fills; `--yes` backs up, then saves. Trades already imported from CSV are not counted twice |
| **Reason tagging** | Tag past trades with "why, back then" | Builds the sample your verdicts draw from; home screen nudges when 5+ are untagged |
| **Weekly review** | Nothing — Monday cron | Last 7 days: consults, verdict-defying decisions, exits, plan alerts (home card + email script) |
| **Cleanup screen** | Let consults go stale | Finds stalled consults, "bought" without fills, undecided actions — one screen to tidy them |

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
Full methodology — metrics (BSS, calibration, ticker-block bootstrap CI), the negative-control framing of the 190-trade null result, and the **pre-registered switching criteria** for when 30 real trades settle — lives in [`docs/EVALUATION.md`](docs/EVALUATION.md) (Korean).

## Architecture

```mermaid
flowchart LR
    B[Browser<br>server-rendered + HTMX] --> R[FastAPI routers]
    R --> S[Service layer — pure functions<br>FIFO · indicators · similarity · verdict · scorecard · report]
    S --> DB[(SQLite file — PostgreSQL optional<br>decisions · fills · conversations · price cache)]
    R -. optional .-> C[Claude API<br>conversational consult → structured record]
    Y[yfinance] -- daily prices --> S
    CRON[cron<br>recompute · backup · review] --> S
```

- Computation lives in **pure functions** with no DB access, covered by unit tests (220+ today; CI runs ruff, pyright, shellcheck, and the full pytest suite twice — on SQLite and on PostgreSQL)
- Consult conversations store Claude API content blocks **append-only, verbatim** (thinking blocks are never modified); structured output has a four-layer defense: strict schema → Pydantic re-validation → retry on error → form fallback
- Without an API key the app runs on form input + keyword tag suggestions (every feature works without an LLM)

## Getting started

No Docker, no database server, no git — the database is a single file, and nothing runs on our servers.

**1. Install [uv](https://docs.astral.sh/uv/)** (it also fetches the right Python for you):

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh                                    # macOS · Linux
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"   # Windows
```

**2. Install and run** (open a new terminal first so `uv` is on your PATH):

```bash
uv tool install git+https://github.com/DongHyunKIM-Hi/investing
ggeol            # http://localhost:8000 opens in your browser
```

The first run asks you to pick a login password (press Enter to have one generated) and keeps everything in
`~/.ggeol` — settings (`.env`), the database, and backups. `ggeol info` shows where; `ggeol backup` /
`ggeol restore FILE --yes` back it up and restore it. Update with `uv tool upgrade ggeol`; `uv tool uninstall ggeol`
removes the program but leaves your data. If `ggeol` is not found, run `uv tool update-shell` and open a new
terminal. Decision record: [ADR-0004](docs/adr/0004-one-line-install.md).

### From source (development)

```bash
cp .env.example .env            # set APP_PASSWORD and SESSION_SECRET — required
uv sync
uv run fastapi dev app/main.py  # http://localhost:8000  (or: uv run ggeol)
```

Run from a checkout, the app keeps its data in the repo folder (`.env`, `data/ggeol.db`) instead of `~/.ggeol`;
set `GGEOL_HOME` to choose another folder. Either way the database is created automatically on first run, and when
a new version changes the schema, the app applies the pending migrations itself on startup — there is no migrate step
to remember. The live deployment runs on this same path ([ADR-0003](docs/adr/0003-sqlite-default.md)).

### Optional: PostgreSQL

```bash
docker compose --profile postgres up -d   # PostgreSQL 16 on localhost:5432
# .env: DATABASE_URL=postgresql+psycopg://ggeol:ggeol@localhost:5432/ggeol
uv run python -m app.schema               # = alembic upgrade head
uv run fastapi dev app/main.py
```

With `ANTHROPIC_API_KEY` in `.env` (`~/.ggeol/.env` for the installed copy) you consult through a Claude conversation; without it, the app uses forms + keyword suggestions — or consult from Claude Code below.

To see the screens with real sample sizes right away, seed the synthetic persona demo (see the docstring at the top of `scripts/demo_persona.py` — 15 tickers, 2.5 years, 400 fills, 350 consults).

### First-use flow
1. **Import** — upload your broker's overseas-stock fill history (CSV/xlsx) and map the columns.
2. **Tag reasons** — attach "why, at the time" to past buys and sells. "Unknown" is fine.
3. **Consult** — from your next trade on, consult before buying or selling. After the verdict, record what you did; outcomes are tracked with or without a CSV.

## Import fills from Meritz Securities (read-only)

Pull your US stock fills without downloading a file. **It never sends orders** — the code refuses every request other
than getting a token and listing overseas order history. Meritz keys, however, have no read-only permission, no IP
allow-list and no paper account: a leaked key lets anyone place real orders from anywhere, so treat it with care.

1. Issue a key under **신청현황** in the [Meritz Open API portal](https://openapi.imeritz.com).
2. Run `ggeol meritz --setup` in a terminal and enter the key. Input is hidden; after a test call succeeds the key is
   saved to this computer's `.env`, readable only by you. Don't paste it into a chat.
3. Preview with `ggeol meritz`, then save with `ggeol meritz --yes`. Limit the period with `--since 2026-01-01`.
4. Revoke the key in the portal when you no longer need it. It stops working immediately.

Fill dates are US trading days, and a trading day still in progress is left for next time. Meritz order history has
**no fees**, so returns look better by the amount of the fees. Korean stocks and non-US markets are not covered.

## Consult from Claude Code (MCP — no server, no API key)

The local-first path: the consult conversation runs on **your own Claude Code subscription** (decision record: [ADR-0001](docs/adr/0001-local-first-distribution.md)).
With the installed copy, register it once (`ggeol info` prints this line with the full path, in case Claude Code
can't find `ggeol` on its PATH):

```bash
claude mcp add ggeol -- ggeol mcp
```

From a source checkout, opening Claude Code inside the repo picks up `.mcp.json` automatically; from elsewhere:
`claude mcp add ggeol -- uv --directory /path/to/investing run python -m app.mcp_server`.

Say "I want to buy TSLA" and Claude opens a consult via `consult_start`, asks for your reasons and plan,
and the moment it calls `consult_record` the verdict comes back. Act/hold (`consult_action`), fills
(`record_fill`), positions, scorecard, and recompute all run on the **same engine** as the web UI —
including Beast-Heart mode enforcement (`beast=True`).

Note: on this path the conversation transcript stays in Claude Code; the DB stores only the structured
record (reasons, emotion, plan) — unlike the web consult, which stores the full conversation append-only.
Verdicts and the scorecard behave identically.

## On your phone

The app runs on your computer; the phone just opens it in a browser (the computer has to be awake). Safest first:

**Tailscale — recommended (anywhere, encrypted, only your own devices).** Install [Tailscale](https://tailscale.com/download)
on the computer and the phone and sign in with the same account (free for personal use). Then, with `ggeol` running:

```bash
tailscale serve --bg 8000   # https://<computer>.<tailnet>.ts.net → this computer's 127.0.0.1:8000
```

Open the printed `https://….ts.net` address on the phone, log in, and "Add to Home Screen" — it opens like an app.
`ggeol` itself still listens only on 127.0.0.1; Tailscale terminates HTTPS with a real certificate (MagicDNS and HTTPS
certificates must be enabled for the tailnet — they are by default for new tailnets). `--bg` keeps it on across reboots;
`tailscale serve status` shows it and `tailscale serve off` stops it. See the
[`tailscale serve` reference](https://tailscale.com/docs/reference/tailscale-cli/serve).

**Same Wi-Fi — quick, home network only.** Run `ggeol --host 0.0.0.0`; it prints the address to type on the phone
(`http://192.168.…:8000`). This traffic, password included, is not encrypted and anyone on that network can reach the login
page — never on café or office Wi-Fi.

Not recommended: public tunnels (ngrok, Cloudflare Tunnel). They put the login page on the internet, and the threat model
below assumes a single user who isn't exposed there (no CSRF tokens).

## Daily operation (optional)

After the US market closes, fetch prices and refresh outcomes and skipped-trade tracking. Same as the "recompute prices & outcomes" button in the UI.

```bash
uv run python scripts/recompute.py              # everything (prints today's positions to check when done)
uv run python scripts/review.py                 # last 7 days: consults, verdict-defying decisions, exits
uv run python scripts/eval_snapshot.py          # scorecard + backtest summary as a markdown row for the ops log
sh scripts/backup.sh                            # DB snapshot → data/backups/ggeol-*.db.gz (failures reported as failures, keeps 30)
sh scripts/restore.sh data/backups/ggeol-XXXX.db.gz --yes    # restore (backs up current state first; .sql.gz for PostgreSQL)
```
```cron
PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin   # cron's default PATH doesn't include uv
0 8 * * 2-6  cd /path/to/investing && uv run python scripts/recompute.py >> data/logs/cron-recompute.log 2>&1
30 8 * * *   cd /path/to/investing && sh scripts/backup.sh >> data/logs/cron-backup.log 2>&1
50 8 * * 1   cd /path/to/investing && uv run python scripts/review.py >> data/logs/cron-review.log 2>&1
```

## Deploying as a container

```bash
docker compose --profile app up -d --build      # app + SQLite in the appdata volume (http://localhost:8000, /health)
curl -s localhost:8000/health                   # DB connectivity, last recompute time, recompute_stale=true after 3+ idle days
```

**On a phone**, open the app in the browser and "Add to Home Screen" — it installs as a PWA (standalone window, app icon; no service worker, keeping the zero-JS promise).

With `LOG_FILE` set, app logs also go to a rotating file (5MB×5); the recompute and review scripts write to sibling files.
For external access, put an HTTPS reverse proxy (Caddy, nginx) in front and change the secrets in `.env`.
Login is single-password session auth, built on the assumption of a single user.

### Threat model — what's covered, what's consciously skipped

Single-user self-hosting is the premise. **Covered**: every route requires a login session (only `/login`, `/health`, `/static` are public);
session cookie is HttpOnly · SameSite=Lax · 14-day expiry (plus Secure via `SECURE_COOKIES=true` behind HTTPS);
failed logins get a 1.5s delay and a WARNING log with the client IP; security headers (CSP, nosniff, `frame-ancestors 'none'`, Referrer-Policy);
pico and htmx are vendored (zero CDN dependency — works offline). **Consciously skipped**: ① CSRF tokens — the SameSite=Lax cookie
never rides cross-site POSTs, CSP `form-action 'self'` pins form targets, and with exactly one user the token-management cost outweighs the benefit.
② `'unsafe-inline'` in CSP `script-src` — needed by three inline handlers and htmx `hx-on`; the primary XSS defense is Jinja auto-escaping.
③ HSTS — the fronting proxy owns TLS. **Both ① and ② must be revisited if this ever becomes multi-user.**

## Known limitations

- The engine's predictive power is unproven — no signal on synthetic data, and defaults stay untouched until 30 real-data samples (see "The honest scorecard" above)
- The conversational consult prompt has only been flow-tested with a fake LLM (quality validation with a real API key is planned)
- Prices come from a single provider, yfinance (a swap-ready Provider protocol exists); past earnings-date indicators are unimplemented for lack of a reliable source
- "What if I had bought" for skipped trades uses that day's close — which may differ from an actually attainable price
- Stop-loss compliance is approximated by close-based maximum drawdown (3% tolerance) — daily bars can't see an intraday stop touch, so this is coarsest for Beast-Heart 1–2 day trades
- Full list in [`CLAUDE.md`](CLAUDE.md) under '알려진 한계'; next steps in [`ROADMAP.md`](ROADMAP.md) (both currently in Korean, like the web UI)

## Development

```bash
uv run pytest -q && uv run ruff check app tests scripts && uv run ruff format --check app tests scripts && uv run pyright
```

Structure and rules are in [`CLAUDE.md`](CLAUDE.md), sample data in [`samples/`](samples/), and demo DBs in the docstrings of `scripts/demo_ionq.py` and `scripts/demo_persona.py`.
