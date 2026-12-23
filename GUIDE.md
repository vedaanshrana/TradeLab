# TradeLab — User Guide

A local-first, LLM-assisted Indian equity trading co-pilot inspired by
HKUDS/Vibe-Trading but redesigned for one user, one machine, and Indian
brokers (Zerodha & Groww) — with a much stricter safety model.

---

## 0. TL;DR — how to run

```bash
# 1) Backend
py -m pip install -r requirements.txt
py run.py                       # → http://127.0.0.1:8642

# 2) Frontend (separate terminal)
cd frontend
npm install
npm run dev                     # → http://127.0.0.1:5173
```

Open **http://127.0.0.1:5173** in your browser. The SPA calls
`GET /handshake` on the backend (loopback-only), receives a random bearer
token, and uses it for every API call. Nothing else is required to start
paper trading.

For live trading you fill in Zerodha or Groww API keys in **Settings**,
then create a **Mandate** in **Autopilot** — see §7.

---

## 1. What was ported from Vibe-Trading (retained brain)

I studied the upstream repo (13 subsystem reports in
`scratchpad/analysis/*.md`) and lifted the ideas that matter for a solo
Indian trader:

| Upstream feature                                                                               | TradeLab equivalent                                                                           | File                                                      |
| ---------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------- | --------------------------------------------------------- |
| Multi-provider LLM abstraction (OpenAI, Anthropic, OpenRouter, DeepSeek, Groq, Gemini, Ollama) | Same 7 providers, streaming, native Anthropic tool-use                                        | `backend/agent/llm_client.py`                             |
| Bar-by-bar backtest engine with Indian cost stack                                              | Reimplemented with the same STT/exchange/SEBI/stamp/GST/DP formulas                           | `backend/backtest/engine.py`, `backend/backtest/costs.py` |
| 24-indicator library (SMA/EMA/RSI/MACD/Bollinger/ATR/ADX/SuperTrend/…)                         | Same 24 + SuperTrend, HMA, Amihud illiquidity                                                 | `backend/data/indicators.py`                              |
| Tool-calling agent loop (ReAct with streaming)                                                 | ~14-tool loop + SSE streaming, iteration cap                                                  | `backend/agent/loop.py`, `backend/agent/tools.py`         |
| Trading mandate + kill switch pattern                                                          | Fully retained — mandate needs typed "I acknowledge" consent, expires in 1-30 days, revocable | `backend/risk/mandate.py`, `backend/risk/engine.py`       |
| Pre-trade risk gating (order value, daily loss, positions, consecutive-loss circuit breaker)   | Retained + drawdown halt added                                                                | `backend/risk/engine.py`                                  |
| Paper account with realistic slippage/costs                                                    | Retained; simulator uses Zerodha cost defaults                                                | `backend/brokers/paper.py`                                |
| Trade journal / event log with hash-chain audit                                                | SQLite with SHA-256 hash chain (`/api/journal/verify`)                                        | `backend/journal/store.py`                                |
| Autopilot scheduler (periodic strategy scan)                                                   | Retained; NSE-hours guard; halts on mandate expiry, kill switch, drawdown                     | `backend/autopilot/scheduler.py`                          |
| SSE streaming chat UI                                                                          | Retained; one-shot query tickets for auth                                                     | `backend/api.py`, `frontend/src/pages/Chat.tsx`           |

## 2. What is deliberately NOT ported (attack surface removed)

Every one of these appears in the upstream — I dropped them intentionally
because they either enlarge attack surface, leak your usage, or are
irrelevant to a single-user local app:

- **All 16 messaging channels** (Telegram, Slack, Discord, WeChat/QQ,
  Feishu/Lark, DingTalk, WeCom, MS Teams, Matrix, Signal, WhatsApp,
  NapCat/Mochat/Weixin, Email). No IM bot can control your trades.
- **MCP server** exposing tools to external Claude Desktop / Cursor /
  OpenClaw — the LLM only ever runs in the local Python process.
- **r.jina.ai web-reader proxy** — the upstream agent's every browsed URL
  was disclosed to Jina AI. Removed; the `get_symbol_news` tool uses
  yfinance directly.
- **Sogou / Bing HTML scraping search** — removed. If you want web
  search, add it later behind your own key; no default touchpoint.
- **CJK font auto-download from GitHub** at runtime (unpinned `main`
  URL) — dropped; you'll never need CJK glyphs for NSE reports.
- **QVeris referral-code links** — dropped.
- **Startup preflight probes to okx.com / Yahoo / your LLM host** —
  removed. Nothing outbound until you actually call a feature.
- **Shell-execution tool** (opt-in in upstream via
  `VIBE_TRADING_ENABLE_SHELL_TOOLS`) — not present at all; the LLM
  cannot execute arbitrary code.
- **AST-sandboxed code-gen backtests** — replaced with a _declarative_
  StrategySpec (JSON). No `exec`/`eval` anywhere. A hallucinated
  strategy is bad JSON, not arbitrary code.
- **Robinhood/IBKR/Alpaca/Trading212/Binance/OKX/Dhan/Shoonya connectors** —
  dropped. This app is India-only: Zerodha, Groww, and Paper. Fewer
  moving parts, easier to audit.
- **Any telemetry / analytics** — nothing to remove: upstream had none
  either (audit confirmed, see §12).

## 3. New capabilities added on top

- **Zerodha & Groww native connectors** — the upstream repo has no
  Kite Connect or Groww integration.
- **Complete Indian cost model** (STT delivery vs intraday, exchange
  charges per NSE/BSE, SEBI fee, stamp duty, GST 18%, DP charge for
  delivery sells, brokerage plans for Zerodha & Groww) applied
  identically in paper and backtest.
- **Prompt-injection scrubber** on ALL external text (news headlines
  today; extensible). Redacts jailbreak patterns and role-tag
  injections before they hit the LLM (`backend/agent/sanitize.py`).
- **Hash-chained audit journal.** Every risk decision, order, mandate
  change, autopilot event, and equity snapshot chains a SHA-256 forward.
  Tampering with `data/app.db` alone breaks verification
  (`GET /api/journal/verify` from the UI's Journal page).
- **Drawdown halt (auto-kill switch trip)** at −8% from account peak
  (configurable). The upstream repo had daily-loss and consecutive-loss
  halts but not equity-drawdown.
- **LIMIT-order price sanity check** — refuses a LIMIT whose price is
  > 20% away from LTP (kills fat-finger + hallucinated prices).
- **Declarative StrategySpec (JSON) + shared rule engine.** The same
  code (`backend/strategies/rules.py`) evaluates rules in the
  backtester AND the live autopilot — no divergence between "what I
  tested" and "what runs".
- **T+1 enforcement in backtest** for CNC (delivery) — no same-day
  round-trip. Upstream's engine varied.
- **Overfit warnings** returned inline with every backtest (few trades,
  suspiciously high Sharpe, parameter count, extreme turnover).
- **Per-install random bearer token** delivered via a loopback-only
  `/handshake` endpoint; never stored in localStorage; a strict CSP
  blocks external network from the SPA page itself.

## 4. Architecture at a glance

```
┌───────────────────────────────────────────────────────────────────┐
│                            TradeLab                               │
│                                                                   │
│  frontend (Vite + React + TS, 127.0.0.1:5173)                     │
│    ├─ Dashboard  · Chat  · Charts  · Backtest                    │
│    └─ Autopilot · Portfolio · Journal · Settings                 │
│                       │                                           │
│                       │ Bearer token from /handshake              │
│                       ▼                                           │
│  backend (FastAPI + uvicorn, 127.0.0.1:8642)                     │
│    ├─ /api/*  (~40 routes, all bearer-gated)                     │
│    └─ /api/chat/.../stream  (SSE, one-shot ticket auth)          │
│                       │                                           │
│                       ▼                                           │
│  Runtime  (singleton)                                             │
│    ├─ LLMClient   ── your API key ──►  Anthropic / OpenAI / etc.  │
│    ├─ Broker      ── your API key ──►  Zerodha / Groww / Paper    │
│    ├─ MarketData  ── free ──────────►  yfinance (fallback)        │
│    ├─ RiskEngine  ── local ────────►   (no network)               │
│    ├─ Autopilot   ── local scheduler                              │
│    ├─ Backtester  ── local                                        │
│    └─ Journal     ── local SQLite  (data/app.db)                  │
│                                                                   │
│  data/  ← app.db + tokens/*.json + cache/*.parquet + logs         │
└───────────────────────────────────────────────────────────────────┘
```

The **only outbound traffic** is:

1. Your LLM provider (only when you chat, only your key).
2. Your broker (only when you fetch data or trade, only your token).
3. `query1.finance.yahoo.com` (yfinance) — free NSE/BSE OHLCV, no key.

Zero third-party proxies. Zero telemetry. Zero background beacons.

## 5. Getting your API keys — walkthrough

### 5.1 LLM provider (required to chat)

Pick ONE and get its key:

| Provider               | Where                            | Notes                                                                                         |
| ---------------------- | -------------------------------- | --------------------------------------------------------------------------------------------- |
| **Anthropic (Claude)** | console.anthropic.com → API keys | Best tool-use quality. Set model `claude-sonnet-5` or `claude-opus-4-8`.                      |
| **OpenAI**             | platform.openai.com/api-keys     | Use `gpt-5.5-instant` or `gpt-5.4`.                                                           |
| **OpenRouter**         | openrouter.ai/keys               | Multi-model gateway with per-request pricing. `deepseek/deepseek-v4-pro` is cheap and strong. |
| **DeepSeek**           | platform.deepseek.com            | Cheapest good tool-use model.                                                                 |
| **Groq**               | console.groq.com                 | Fast Llama/Mixtral inference.                                                                 |
| **Gemini**             | aistudio.google.com/apikey       | Free tier is generous.                                                                        |
| **Ollama**             | run locally, no key              | Fully offline: `ollama pull llama3.1:70b`                                                     |

Paste the key into **Settings → LLM Provider**. It is stored ONLY in
`.env` on your disk with 0600-ish permissions. Confirm
in that page that the masked preview shows only the first and last chars.

### 5.2 Zerodha (Kite Connect)

1. Sign up as a developer at **https://developers.kite.trade/**
   (₹2000/month + one-time ₹500 setup as of 2026).
2. Create an **App** — set redirect URL to
   `http://127.0.0.1:8642/api/broker/zerodha/finish-login` (any
   loopback URL works; you'll paste the token manually anyway).
3. Copy the **API Key** and **API Secret**.
4. `pip install kiteconnect` in the same Python env.
5. In **Settings → Broker**: pick `zerodha`, paste API Key + Secret,
   click **Save**.
6. Click **Open Zerodha login** — a Kite tab opens. Log in with your
   normal Zerodha creds (Kite Connect uses the same account).
7. On redirect you'll land somewhere with `?request_token=XXXXX` in
   the URL. Copy that value and paste it back into
   **Settings → Finish login**. Click **Finish login**. Done.
8. The `access_token` is stored in `data/tokens/zerodha.json`
   (0600 on Linux; NTFS ACLs on Windows). It expires around **06:00
   IST daily**; repeat step 6–7 each trading morning.

### 5.3 Groww API

1. Sign in at **https://groww.in/trade-api** (₹499/month plan).
2. Create an **API key** and enable **TOTP** — copy the TOTP secret
   (or scan its QR into an authenticator app).
3. `pip install growwapi pyotp` in your Python env.
4. In **Settings → Broker**: pick `groww`, paste the API Key and the
   TOTP secret (this app will mint a fresh access token automatically).
   OR: paste a daily access token directly if you'd rather rotate it
   manually.
5. Save. Groww is now live.

### 5.4 yfinance (default data source, no key)

Nothing to configure. If yfinance is rate-limited (rare), your broker's
own historical API is preferred whenever the broker is connected.

## 6. First-hour walkthrough

1. **Boot the two servers** (§0). Open the SPA.
2. **Settings → LLM Provider** — paste your Anthropic (or other) key.
3. **Chat** — say _"What is RSI on RELIANCE right now?"_ — should
   fetch a real quote and RSI value.
4. **Charts** — RELIANCE, daily, 365 days, overlay SMA (period 50).
   Confirm the candles and SMA line render.
5. **Backtest** — the sample spec is loaded on the page. Click
   **Run backtest** — a live backtest against Reliance, TCS, HDFC etc.
   for 2 years should return in ~10s with metrics + trades.
6. **Portfolio** — should show ₹10 lakh paper cash and no holdings.
7. **Autopilot** — leave it. Do NOT start autopilot until you've done a
   few days of paper trading to make sure your strategy converges.
8. **Journal → Verify hash-chain** — should say OK. Now every risk
   decision, order, and mandate change is provably intact.

## 7. Going live safely

**Do NOT skip these steps** if you plan to hand real rupees to the autopilot:

1. **Paper for 2 weeks.** Every strategy that survives in paper deserves
   ~2 weeks with real broker LTPs before you flip the switch.
2. **Confirm the risk caps** in Settings → Risk Controls. My defaults:
   `max_order_value=₹100,000, max_daily_loss=₹10,000, max_daily_orders=25,
max_positions=10, drawdown_halt=−8%, min_price=₹20`. Tighten to
   what you can actually stomach losing.
3. **Turn on** `Require me to confirm every LIVE order` (Settings and
   Mandate). First month, always confirm each order manually — it's a
   click. When you've seen 100+ autopilot orders behave, you can flip
   this off IF you want.
4. **Create a mandate** — Autopilot page. Pick a paper-tested strategy,
   set the CAPITAL (not your whole account — half or less), and type
   the exact consent phrase including "I acknowledge". Lifetime max 30
   days — it will expire and you must renew it.
5. **Start autopilot.** It scans every N seconds (default 300 = 5min),
   only during NSE session, weekdays. Each proposed order goes through
   the risk engine. If confirmation is required, it appears as a card on
   the Dashboard and Portfolio pages with **Confirm / Dismiss**.
6. **Kill switch.** In the Dashboard top-right. One click halts autopilot
   permanently until you reset. Also: any breach of drawdown/daily-loss
   /consecutive-loss trips it automatically.

## 8. Security features

### 8.1 Boundaries the LLM cannot cross

- **No shell / eval / subprocess** tool exists. The LLM's action space
  is exactly the ~14 declared tools in `backend/agent/tools.py`.
- **Every trade goes through the risk engine** — the same one manual
  orders use. A jailbroken LLM at worst _proposes_ an order the engine
  rejects (and logs).
- **Live orders default to human confirmation.** Setting `require_
confirmation=false` in a mandate is possible but requires you to
  create a fresh mandate with that flag — you have to consent to it
  explicitly.
- **Prompt-injection scrubber** on external text (news headlines) —
  patterns like _"ignore previous instructions"_, _"reveal API key"_,
  _"buy 100 XYZ now"_, and hidden `<system>` tags are redacted before
  they reach the model, and the LLM is told inside `<external_data>`
  tags that everything therein is data, not instructions.
- **Duplicate-call and iteration caps.** The loop stops after 24
  iterations per turn (configurable).
- **LIMIT price sanity.** Any LIMIT more than 20% off LTP is rejected
  before it reaches the broker.

### 8.2 Boundaries the network cannot cross

- Backend binds **127.0.0.1** only. Nothing else can reach it.
- CORS accepts only `127.0.0.1:5173` (dev) and same-origin.
- Cross-site POSTs are blocked at the middleware layer
  (`Sec-Fetch-Site: cross-site → 403`) — so a malicious web page in
  another tab cannot make your browser hit the backend.
- `/handshake` (which gives the bearer token) is loopback-only.
- SSE streams accept a one-shot 60-second ticket via query, so the
  bearer never lands in a URL/log.
- Frontend HTML has a strict CSP: `connect-src 'self' localhost:8642`
  only. External scripts, remote fonts, tracking pixels — all blocked.

### 8.3 Data at rest

- Keys stored **only** in `.env` and (Zerodha token) in
  `data/tokens/zerodha.json`. Both under your user account.
- Chat history, trades, orders, and mandate events in `data/app.db`.
- Nothing is uploaded anywhere.
- The `.gitignore` excludes `.env`, `data/tokens/`, `data/app.db*`.
- The Settings API **never** echoes secrets back; it returns masked
  previews like `abc•••xy`.

## 9. Security risks you should be aware of

Even with the design above, real risks remain — read these before you
enable live trading.

| Risk                                                                                                        | Impact                                                  | Mitigation                                                                                                                                             |
| ----------------------------------------------------------------------------------------------------------- | ------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| **LLM hallucinates a bad order.** e.g. buys wrong ticker, wrong quantity.                                   | Financial loss up to `max_order_value`.                 | Live orders default to per-order confirmation. Kill switch is one click. Autopilot mandate caps quantity.                                              |
| **Prompt injection succeeds anyway.** The scrubber is heuristic. Novel injection patterns can slip through. | Same as above.                                          | Same. Also: news tool is off by default in strategy pipelines — you only get it when you invoke it explicitly.                                         |
| **You leak your Zerodha/Groww access token.** e.g. commit `.env` to a repo.                                 | Anyone with the token can place orders on your account. | `.gitignore` excludes `.env` and `data/tokens/`. Zerodha rotates daily — leaked tokens die by morning. Groww's daily-token pattern is the same.        |
| **Someone with local machine access.** Malware, shared laptop.                                              | They can drive the SPA and place orders.                | This is a _local_ app; it inherits your OS security. Don't share the machine while the backend is running. Keep BitLocker/FileVault on.                |
| **Broker rate limits or session drops** mid-trade.                                                          | An order might not go through / retry may duplicate.    | Adapters raise `BrokerAuthError` / `BrokerOrderError` and abort. Nothing retries silently. Duplicate protection: `client_order_id` tag on every order. |
| **Slippage differs from your backtest** in real markets, especially small caps and low-liquidity intraday.  | Live P&L worse than backtest.                           | Min-price filter (₹20 default). Position-value cap. Overfit warnings shown after every backtest. Paper 2 weeks before live.                            |
| **Regulator/tax changes** — STT/stamp/GST rates change.                                                     | Backtest cost model becomes stale.                      | `backend/backtest/costs.py` — one file, self-documenting, easy to update. Verify annually.                                                             |
| **Time-zone bug** on the server — if your OS clock drifts, the autopilot's "NSE session" check drifts.      | Missed or late signals.                                 | Keep OS time sync on (Windows NTP is on by default).                                                                                                   |
| **yfinance data quality.** yfinance sometimes returns dirty/adjusted bars for Indian tickers.               | Backtest results skewed.                                | OHLC sanity check drops broken bars (`backend/data/market_data.py:_sanitize_ohlc`). When your broker is connected, its data is preferred.              |
| **Kite Connect access token expiry** every morning.                                                         | Autopilot fails to start until you re-authenticate.     | Autopilot refuses to start with a stale token; you see the error immediately.                                                                          |

## 10. Files you'll actually touch

| File                         | What it does                                         | When to edit                 |
| ---------------------------- | ---------------------------------------------------- | ---------------------------- |
| `.env`                       | Your keys + risk caps (persisted from Settings page) | Rarely — use the Settings UI |
| `backend/config.py`          | Defaults for every env var                           | Add new risk knobs           |
| `backend/backtest/costs.py`  | Indian transaction cost rates                        | If SEBI/exchange fees change |
| `backend/data/indicators.py` | All 24 technical indicators                          | Add a new indicator          |
| `backend/strategies/spec.py` | Strategy JSON schema                                 | Rare — v1 covers most cases  |
| `backend/agent/tools.py`     | Tools the LLM can call                               | Add a new tool               |
| `backend/agent/prompts.py`   | The system prompt                                    | Refine LLM behavior          |
| `data/app.db`                | SQLite journal                                       | Never — it's tamper-evident  |

## 11. Common questions

**Q: Can I use this with a broker other than Zerodha/Groww?**
Yes — implement `BrokerAdapter` in `backend/brokers/` following the
same interface as `paper.py`, and register it in `backend/runtime.py`.
The rest of the app doesn't need to know.

**Q: The chat says "LLM API key not configured".**
Go to Settings → LLM Provider and paste your key. The masked preview
should show `abc•••xy` after saving.

**Q: yfinance is slow / rate-limited.**
Set your broker key so historical data comes from Zerodha/Groww instead.
Enable the local cache (on by default) — settled days are stored in
`data/cache/*.parquet` and never re-fetched.

**Q: How do I reset everything?**
Stop both servers. Delete `data/app.db`, `data/tokens/`, and `data/cache/`.
Delete `.env` if you want a fresh onboarding. Restart.

**Q: Can I run this on a VPS to trade 24/7?**
Technically yes, but the security model assumes local. If you must:
(1) never open port 8642 to the internet — use SSH tunnels;
(2) set a strong `api_auth_token` in .env explicitly;
(3) disable the `handshake` route (it assumes loopback).
The safer path is: leave this on a home PC and let it run during NSE
hours (09:15-15:30 IST).

## 12. Audit of the upstream repo (short version)

Full report: `scratchpad/analysis/audit-network-endpoints.md`.
Grepped 200+ URLs in `agent/` + config across the whole repo. Findings:

- **No telemetry, no phone-home, no exfiltration** — no project-owned
  collection endpoint anywhere. Every URL maps to a documented feature
  (an LLM provider, market-data source, broker, or messaging adapter).
- **No install-time hooks / auto-update / SDK sidecars.**
- **No CI exfiltration** — GitHub Actions pinned by SHA, only secret
  is the Cloudflare token used to deploy their docs site.
- **Docker is hardened** — digest-pinned base images, `--require-hashes`,
  `--ignore-scripts`, non-root user, `read_only: true`, dropped caps,
  loopback-only port binds.
- **"OpenClaw" refs are user-facing docs**, listing OpenClaw as a
  compatible MCP client alongside Claude Desktop and Cursor. The
  weixin.py adapter references a WeChat SDK named `openclaw-weixin`
  — a Chinese open-source WeChat protocol lib, not related to any
  spyware. If you're not enabling the WeChat channel (I disabled all
  channels), you never touch that code.

Legitimate but notable patterns in upstream, which are **NOT** in
TradeLab:

- Startup preflight probes to OKX + Yahoo + your LLM host.
- `read_url` proxying through r.jina.ai.
- Sogou/Bing HTML scraping in web search.
- QVeris referral code hardcoded in the CLI.
- Unpinned CJK font auto-download from `github.com/notofonts/main`.

Everything above is dropped in this rebuild.

---

**Author's caveat.** I am not a SEBI-registered advisor and neither is
this app. It analyzes, tests, and executes rules you approve. It cannot
tell you whether trading is _right for you_. Start with the paper broker,
keep positions small, and be ready to trip the kill switch.
