# TradeLab — Product Requirements & User Guide

> **Local-first, safety-hardened Indian equity trading co-pilot** with an LLM agent, declarative strategy backtester, mandate-gated autopilot, deterministic risk engine, and Zerodha / Groww / Paper broker adapters.

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](https://www.python.org/)
[![React 18 + Vite](https://img.shields.io/badge/Frontend-React%2018%20%2B%20Vite-61DAFB.svg)](https://vitejs.dev/)
[![Deploy with Vercel](https://vercel.com/button)](https://vercel.com/new/clone?repository-url=https%3A%2F%2Fgithub.com%2FYOUR_USERNAME%2FYOUR_REPO&env=API_AUTH_TOKEN,LLM_PROVIDER,LLM_MODEL,LLM_API_KEY,LLM_RPM_LIMIT,LLM_TPM_LIMIT)

---

## Live Deployment (Vercel)

You can deploy **TradeLab** directly to **Vercel** in one click using the included [`vercel.json`](vercel.json) and [`api/index.py`](api/index.py):

1. Push this repository to your GitHub account.
2. Replace `YOUR_USERNAME` and `YOUR_REPO` in the **Deploy with Vercel** button URL above (or import the repository in [Vercel](https://vercel.com/new)).
3. Set the following **Environment Variables** in Vercel:
   - `API_AUTH_TOKEN`: a strong random secret used to unlock the UI.
   - `LLM_PROVIDER`: `groq` (default)
   - `LLM_MODEL`: `openai/gpt-oss-120b` (default)
   - `LLM_API_KEY`: your Groq API key
   - `LLM_RPM_LIMIT`: `30` (sliding-window requests/min cap)
   - `LLM_TPM_LIMIT`: `8000` (sliding-window tokens/min cap)
4. Open your live `.vercel.app` URL, paste your `API_AUTH_TOKEN` to unlock the UI, and start paper trading immediately.

> **Note on Vercel Serverless:** Vercel's `/tmp` storage is ephemeral across cold starts, and serverless functions have a 60s max duration. For persistent SQLite journaling, long-running Autopilot scans, or real-money live trading with Zerodha/Groww, run locally on `127.0.0.1` or via Docker.

---

## 1. Product Requirements Document (PRD)

### 1.1 Executive Summary & Vision
Retail and systematic Indian equity traders often rely on fragmented tools: spreadsheets for position sizing, separate charting terminals, unverified LLM scripts that `exec()` arbitrary code, and bloated multi-market bots with hidden telemetry. **TradeLab** unifies research, backtesting, risk-checked execution, and cryptographic trade auditing into a single, transparent, open-source application tailored exclusively for **NSE / BSE** equities.

### 1.2 Target Users
- **Discretionary & Systematic Indian Equity Traders** who want an AI research co-pilot that respects strict, deterministic risk limits.
- **Quantitative Developers** who want a clean, auditable Python + TypeScript codebase for NSE/BSE backtesting (including realistic Indian statutory charges) and paper/live execution.

### 1.3 Core Capabilities & Architecture

```
┌─────────────────────────────────────────────────────────────────────────┐
│                    React + TypeScript SPA (frontend/)                   │
│  Dashboard · Chat · Charts · Backtest · Autopilot · Portfolio · Journal │
└───────────────────────────────────┬─────────────────────────────────────┘
                                    │ HTTP + SSE (Bearer Token Auth)
┌───────────────────────────────────▼─────────────────────────────────────┐
│                      FastAPI Server (backend/api.py)                    │
├──────────────┬──────────────┬──────────────┬──────────────┬─────────────┤
│  LLM Agent   │  Strategies  │  Backtester  │  Autopilot   │   Journal   │
│  agent/      │  strategies/ │  backtest/   │  autopilot/  │   journal/  │
│  Tool loop & │  Declarative │  Bar-by-bar  │  Mandate-    │  SQLite +   │
│  sanitizer   │  StrategySpec│  & INR costs │  gated scan  │  SHA-256    │
├──────────────┴──────────────┴──────────────┴──────────────┴─────────────┤
│                   Risk Engine & Kill Switch (backend/risk/)             │
├─────────────────────────────────────────────────────────────────────────┤
│       Brokers (Paper · Zerodha · Groww)  |  Market Data (yfinance)      │
└─────────────────────────────────────────────────────────────────────────┘
```

### 1.4 Functional Requirements

| ID | Module | Requirement |
| :--- | :--- | :--- |
| **FR-1** | **AI Co-Pilot (`backend/agent/`)** | Multi-provider LLM tool-use loop (default `groq` / `openai/gpt-oss-120b`; also supports `anthropic`, `openai`, `openrouter`, `deepseek`, `gemini`, `ollama`) with streaming SSE responses, 60s sliding-window RPM/TPM rate limiting (`30 RPM` / `8000 TPM`), automatic `429` exponential-backoff retries, structured error handling, and prompt-injection scrubbing (`sanitize.py`). |
| **FR-2** | **Declarative Strategies (`backend/strategies/`)** | JSON/Pydantic `StrategySpec` with rule-group evaluation over 24 technical indicators (`backend/data/indicators.py`). Zero dynamic `exec()` or arbitrary code generation. |
| **FR-3** | **Backtesting Engine (`backend/backtest/`)** | Bar-by-bar simulation incorporating Indian equity transaction costs (brokerage, STT, exchange fees, SEBI charges, stamp duty, GST) and performance metrics (CAGR, Sharpe, Sortino, Max Drawdown, Win Rate). |
| **FR-4** | **Broker Adapters (`backend/brokers/`)** | Unified `BrokerAdapter` interface supporting **Paper** (default, ₹10,00,000 virtual capital), **Zerodha** (Kite Connect), and **Groww** (TOTP / daily token). |
| **FR-5** | **Risk Engine & Kill Switch (`backend/risk/`)** | Independent pre-trade validation enforcing max order value, max daily loss, max daily orders, max open positions, max position concentration %, consecutive-loss circuit breaker, drawdown halt %, penny-stock price floor, and banned symbols list. |
| **FR-6** | **Mandate-Gated Autopilot (`backend/autopilot/`)** | Periodic strategy scanner that starts **OFF** on boot and requires an explicit signed **Mandate** + optional LLM sanity review before placing or queuing orders. |
| **FR-7** | **Tamper-Evident Journal (`backend/journal/`)** | Append-only SQLite event log with SHA-256 hash chaining verifiable via `/api/journal/verify`. |

### 1.5 Non-Functional & Security Requirements
- **Local-First by Default:** Binds strictly to `127.0.0.1:8642` unless `HOST=0.0.0.0` is explicitly configured for container deployment.
- **Zero Telemetry & Zero Third-Party Proxies:** All network traffic goes strictly between you, your configured LLM provider, your broker API, and Yahoo Finance (`yfinance`) for market data fallback.
- **Loopback Handshake / Bearer Auth:** Local dev sessions automatically fetch a per-start random bearer token from `/handshake` (loopback-only). Remote deployments require manual entry of `API_AUTH_TOKEN`.
- **Live Trade Confirmation:** `RISK_REQUIRE_LIVE_CONFIRMATION=true` requires explicit UI approval before any real-money order is transmitted.

---

## 2. User Guide — Running & Using the Application

### 2.1 Local Quick Start

**Prerequisites:** Python 3.11+ and Node.js 18+.

1. **Configure environment (optional for paper trading):**
   ```bash
   cp .env.example .env
   ```
2. **Start the Backend (Terminal 1):**
   ```bash
   pip install -r requirements.txt
   python run.py
   # Backend runs at http://127.0.0.1:8642
   ```
3. **Start the Frontend (Terminal 2):**
   ```bash
   cd frontend
   npm install
   npm run dev
   # Frontend runs at http://127.0.0.1:5173
   ```
4. Open **http://127.0.0.1:5173** in your browser. The app connects automatically via `/handshake`.

### 2.2 Docker Quick Start (Single Container)

```bash
docker build -t tradelab .
docker run -p 8642:8642 -e API_AUTH_TOKEN=choose-a-strong-token tradelab
```
Open **http://localhost:8642** and enter your `API_AUTH_TOKEN` to unlock the workspace.

### 2.3 Step-by-Step Workflow

1. **Configure LLM & Broker (`Settings` page):**
   - Select your LLM provider (`anthropic`, `openai`, `gemini`, `deepseek`, `groq`, `openrouter`, or `ollama`) and paste your API key.
   - Keep **Paper** selected to test risk-free with ₹10,00,000 simulated capital, or configure **Zerodha** / **Groww** credentials for live market access.
2. **Research & Charting (`Chat` & `Charts` pages):**
   - Ask the AI co-pilot to analyze NSE/BSE symbols (e.g., `RELIANCE`, `TCS`, `HDFCBANK`), inspect indicators, or draft a `StrategySpec`.
3. **Validate with Historical Data (`Backtest` page):**
   - Run strategies across historical bars with realistic Indian brokerage and statutory taxes before risking capital.
4. **Automate Safely (`Autopilot` page):**
   - Define a **Mandate** specifying capital limits and risk caps, then enable Autopilot. Every signal passes through the hard **Risk Engine** before execution.
5. **Audit Everything (`Portfolio` & `Journal` pages):**
   - Monitor open positions, realized/unrealized P&L, and verify the SHA-256 hash chain of every action recorded in the journal.

---

## 3. Project Structure

```
├── api/
│   └── index.py        # Vercel serverless entrypoint for FastAPI
├── backend/
│   ├── agent/          # LLM client (rate-limited + retries), prompts, sanitizer, tools
│   ├── autopilot/      # Periodic mandate-gated strategy scanner
│   ├── backtest/       # Bar-by-bar engine, Indian cost model, performance metrics
│   ├── brokers/        # BrokerAdapter protocol + Paper, Zerodha, Groww adapters
│   ├── data/           # Market data router (broker → yfinance) + 24 indicators
│   ├── journal/        # SQLite append-only event store with SHA-256 hash chain
│   ├── risk/           # Deterministic RiskEngine, Mandate, and KillSwitch
│   ├── strategies/     # Declarative StrategySpec and rule evaluator
│   ├── api.py          # FastAPI server (REST + SSE + production SPA serving)
│   ├── config.py       # Central Pydantic settings schema
│   └── runtime.py      # Application runtime wiring
├── frontend/           # Vite + React + TypeScript SPA
├── .env.example        # Environment variable template
├── Dockerfile          # Multi-stage production build (Node + Python)
├── GUIDE.md            # In-depth architectural & operational handbook
├── LICENSE             # MIT License
├── requirements.txt    # Python dependencies
├── run.py              # Local & container entrypoint
└── vercel.json         # Vercel full-stack deployment configuration
```

---

## 4. Disclaimer & License

**Disclaimer:** TradeLab is open-source software for educational, research, and personal workflow automation purposes. It is **not** a SEBI-registered investment advisor. Algorithmic and equity trading carry substantial financial risk; always test thoroughly in Paper mode and review all risk limits before enabling live orders.

Licensed under the [MIT License](LICENSE).
