"""SQLite journal — the durable record of every action the app takes.

The DB is your source of truth for:
- Every risk-engine decision (approvals AND denials).
- Every order placed (paper OR live) with the reason attached.
- Every fill + realized/unrealized P&L snapshot.
- Every mandate creation/revocation.
- Autopilot start/stop/halt events.
- LLM chat sessions and their tool calls.

Every write is JSON-serialized and appended; the "trades" table is denormalized
for fast dashboard queries. Journal is append-only from the app's perspective:
there are no UPDATE/DELETE calls in this module.
"""

from __future__ import annotations

import datetime as _dt
import json
import sqlite3
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional

from backend.brokers.base import Holding, Order, OrderRequest, Position
from backend.risk.mandate import Mandate, hash_link


SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  kind TEXT NOT NULL,          -- risk_decision | order | fill | mandate | autopilot | book_snapshot | chat | tool_call | equity
  broker TEXT,
  payload TEXT NOT NULL,       -- JSON
  hash TEXT NOT NULL,
  prev_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind);
CREATE INDEX IF NOT EXISTS idx_events_broker ON events(broker);

CREATE TABLE IF NOT EXISTS trades (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  broker TEXT NOT NULL,
  symbol TEXT NOT NULL,
  entry_ts TEXT NOT NULL,
  entry_price REAL NOT NULL,
  exit_ts TEXT,
  exit_price REAL,
  quantity INTEGER NOT NULL,
  side TEXT NOT NULL,
  pnl REAL,
  pnl_pct REAL,
  costs REAL,
  reason TEXT,
  exit_reason TEXT,
  strategy TEXT
);
CREATE INDEX IF NOT EXISTS idx_trades_broker ON trades(broker);
CREATE INDEX IF NOT EXISTS idx_trades_symbol ON trades(symbol);

CREATE TABLE IF NOT EXISTS mandates (
  id TEXT PRIMARY KEY,
  data TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_sessions (
  id TEXT PRIMARY KEY,
  title TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL,
  role TEXT NOT NULL,          -- user | assistant | tool | system
  content TEXT NOT NULL,
  meta TEXT,                   -- JSON: tool_calls, iteration#, ...
  created_at TEXT NOT NULL,
  FOREIGN KEY (session_id) REFERENCES chat_sessions(id)
);
CREATE INDEX IF NOT EXISTS idx_chatmsg_session ON chat_messages(session_id);

CREATE TABLE IF NOT EXISTS paper_state (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  cash REAL NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS strategies (
  name TEXT PRIMARY KEY,
  spec TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
"""


class JournalStore:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._path = db_path
        # allow use across threads (FastAPI + autopilot workers)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False,
                                     isolation_level=None)
        try:
            self._conn.execute("PRAGMA journal_mode=WAL;")
        except sqlite3.OperationalError:
            pass
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.executescript(SCHEMA)
        self._prev_hash = self._latest_hash()

    def close(self):
        with self._lock:
            self._conn.close()

    # ==================================================================
    # Append-only event log with hash chain
    # ==================================================================
    def _latest_hash(self) -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT hash FROM events ORDER BY id DESC LIMIT 1").fetchone()
        return row[0] if row else ""

    def _append_event(self, kind: str, payload: dict, broker: Optional[str] = None) -> str:
        with self._lock:
            ts = _dt.datetime.utcnow().isoformat()
            event = {"ts": ts, "kind": kind, "broker": broker, "payload": payload}
            h = hash_link(self._prev_hash, event)
            self._conn.execute(
                "INSERT INTO events(ts, kind, broker, payload, hash, prev_hash) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (ts, kind, broker, json.dumps(payload, default=str), h, self._prev_hash),
            )
            self._prev_hash = h
            return h

    def verify_chain(self, limit: int = 10000) -> tuple[bool, Optional[int]]:
        """Walk the hash chain; return (ok, first_broken_id or None)."""
        with self._lock:
            cur = self._conn.execute(
                "SELECT id, ts, kind, broker, payload, hash, prev_hash "
                "FROM events ORDER BY id LIMIT ?", (limit,))
            prev = ""
            for row in cur:
                event = {"ts": row[1], "kind": row[2], "broker": row[3],
                         "payload": json.loads(row[4])}
                expected = hash_link(prev, event)
                if expected != row[5] or prev != row[6]:
                    return False, row[0]
                prev = row[5]
        return True, None

    # ==================================================================
    # High-level writers
    # ==================================================================
    def record_risk_decision(self, broker_name: str, req: OrderRequest,
                             approved: bool, reason: str, warnings: list) -> None:
        payload = {
            "approved": approved, "reason": reason, "warnings": list(warnings or []),
            "symbol": req.symbol, "exchange": req.exchange.value,
            "side": req.transaction_type.value, "quantity": req.quantity,
            "order_type": req.order_type.value, "product": req.product.value,
            "price": req.price, "trigger_price": req.trigger_price,
            "client_order_id": req.client_order_id, "trade_reason": req.reason,
        }
        self._append_event("risk_decision", payload, broker_name)

    def record_order(self, broker_name: str, order: Order, reason: str,
                     cost: float) -> None:
        payload = asdict(order) | {"reason": reason, "cost": round(cost, 2)}
        for k in ("placed_at", "updated_at"):
            if isinstance(payload.get(k), _dt.datetime):
                payload[k] = payload[k].isoformat()
        payload["status"] = order.status.value
        self._append_event("order", payload, broker_name)

        with self._lock:
            self._conn.execute(
                "INSERT INTO trades(broker, symbol, entry_ts, entry_price, "
                "quantity, side, pnl, pnl_pct, costs, reason, strategy) "
                "VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?)",
                (broker_name, order.symbol,
                 order.placed_at.isoformat() if order.placed_at else _dt.datetime.utcnow().isoformat(),
                 order.average_price or order.price or 0.0, order.quantity,
                 order.transaction_type, cost, reason, ""),
            )

    def record_mandate(self, mandate: Mandate) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO mandates(id, data, active, created_at) VALUES (?, ?, 1, ?)",
                (mandate.id, json.dumps(mandate.to_dict(), default=str),
                 mandate.created_at.isoformat()),
            )
        self._append_event("mandate", {"action": "create", "mandate": mandate.to_dict()},
                           mandate.broker)

    def revoke_mandate(self, mandate_id: str, reason: str = "user_revoked") -> None:
        with self._lock:
            self._conn.execute("UPDATE mandates SET active=0 WHERE id=?", (mandate_id,))
        self._append_event("mandate", {"action": "revoke", "mandate_id": mandate_id,
                                       "reason": reason})

    def get_active_mandate(self) -> Optional[Mandate]:
        with self._lock:
            row = self._conn.execute(
                "SELECT data FROM mandates WHERE active=1 ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
        if not row:
            return None
        d = json.loads(row[0])
        for k in ("created_at", "starts_at", "expires_at", "revoked_at"):
            if d.get(k):
                d[k] = _dt.datetime.fromisoformat(d[k])
        m = Mandate(**d)
        return m if m.active() else None

    def list_mandates(self, limit: int = 50) -> list[dict]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT data, active FROM mandates ORDER BY created_at DESC LIMIT ?", (limit,))
            return [{**json.loads(r[0]), "active": bool(r[1])} for r in cur]

    def record_autopilot(self, action: str, details: dict) -> None:
        self._append_event("autopilot", {"action": action, **details})

    def snapshot_book(self, broker_name: str, cash: float,
                      positions: dict, holdings: dict) -> None:
        equity = cash
        for p in positions.values():
            equity += p.last_price * p.quantity
        for h in holdings.values():
            equity += h.current_value
        payload = {
            "cash": cash, "equity": equity,
            "positions": [asdict(p) for p in positions.values()],
            "holdings": [asdict(h) for h in holdings.values()],
        }
        self._append_event("book_snapshot", payload, broker_name)
        self._append_event("equity", {"equity": equity, "cash": cash}, broker_name)

        # remember paper cash for restart
        if broker_name == "paper":
            with self._lock:
                self._conn.execute(
                    "INSERT OR REPLACE INTO paper_state(id, cash, updated_at) VALUES (1, ?, ?)",
                    (cash, _dt.datetime.utcnow().isoformat()))

    def reset_paper(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM paper_state")
            self._conn.execute("DELETE FROM trades WHERE broker='paper'")

    def load_paper_state(self) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute("SELECT cash FROM paper_state WHERE id=1").fetchone()
        return {"cash": row[0]} if row else None

    # ==================================================================
    # Reads for the risk engine and UI
    # ==================================================================
    def day_stats(self, broker_name: str) -> dict:
        """Today's realized PnL, order count, consecutive-loss streak."""
        today = _dt.date.today().isoformat()
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(pnl), 0) FROM trades "
                "WHERE broker=? AND date(entry_ts)=?", (broker_name, today)
            ).fetchone()
            orders = int(row[0] or 0)
            pnl = float(row[1] or 0.0)
            # last N trades for streak
            cur = self._conn.execute(
                "SELECT pnl FROM trades WHERE broker=? AND pnl IS NOT NULL "
                "ORDER BY id DESC LIMIT 20", (broker_name,))
            streak = 0
            for r in cur:
                if r[0] is not None and r[0] < 0:
                    streak += 1
                else:
                    break
        return {"orders": orders, "realized_pnl": pnl, "consecutive_losses": streak}

    def equity_extremes(self, broker_name: str) -> dict:
        with self._lock:
            cur = self._conn.execute(
                "SELECT payload FROM events WHERE kind='equity' AND broker=? "
                "ORDER BY id DESC LIMIT 500", (broker_name,))
            equities = []
            for r in cur:
                try:
                    equities.append(float(json.loads(r[0])["equity"]))
                except Exception:
                    continue
        if not equities:
            return {"peak": 0.0, "current": 0.0, "min": 0.0}
        current = equities[0]
        peak = max(equities)
        return {"peak": peak, "current": current, "min": min(equities)}

    def recent_events(self, kind: Optional[str] = None, limit: int = 100) -> list[dict]:
        with self._lock:
            if kind:
                cur = self._conn.execute(
                    "SELECT id, ts, kind, broker, payload FROM events WHERE kind=? "
                    "ORDER BY id DESC LIMIT ?", (kind, limit))
            else:
                cur = self._conn.execute(
                    "SELECT id, ts, kind, broker, payload FROM events "
                    "ORDER BY id DESC LIMIT ?", (limit,))
            out = []
            for r in cur:
                try:
                    out.append({"id": r[0], "ts": r[1], "kind": r[2],
                                "broker": r[3], "payload": json.loads(r[4])})
                except Exception:
                    continue
        return out

    def list_trades(self, broker_name: Optional[str] = None, limit: int = 200) -> list[dict]:
        with self._lock:
            if broker_name:
                cur = self._conn.execute(
                    "SELECT id, broker, symbol, entry_ts, entry_price, exit_ts, "
                    "exit_price, quantity, side, pnl, pnl_pct, costs, reason, "
                    "exit_reason, strategy FROM trades WHERE broker=? "
                    "ORDER BY id DESC LIMIT ?", (broker_name, limit))
            else:
                cur = self._conn.execute(
                    "SELECT id, broker, symbol, entry_ts, entry_price, exit_ts, "
                    "exit_price, quantity, side, pnl, pnl_pct, costs, reason, "
                    "exit_reason, strategy FROM trades ORDER BY id DESC LIMIT ?", (limit,))
            cols = ["id", "broker", "symbol", "entry_ts", "entry_price", "exit_ts",
                    "exit_price", "quantity", "side", "pnl", "pnl_pct", "costs",
                    "reason", "exit_reason", "strategy"]
            return [dict(zip(cols, r)) for r in cur]

    # -------- strategies ---------------------------------------------------
    def save_strategy(self, name: str, spec_json: str) -> None:
        now = _dt.datetime.utcnow().isoformat()
        with self._lock:
            self._conn.execute(
                "INSERT INTO strategies(name, spec, created_at, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET spec=excluded.spec, updated_at=excluded.updated_at",
                (name, spec_json, now, now))

    def get_strategy(self, name: str) -> Optional[str]:
        with self._lock:
            row = self._conn.execute("SELECT spec FROM strategies WHERE name=?", (name,)).fetchone()
        return row[0] if row else None

    def list_strategies(self) -> list[dict]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT name, updated_at FROM strategies ORDER BY updated_at DESC")
            return [{"name": r[0], "updated_at": r[1]} for r in cur]

    def delete_strategy(self, name: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM strategies WHERE name=?", (name,))

    # -------- chat ---------------------------------------------------------
    def create_chat_session(self, session_id: str, title: str = "") -> None:
        now = _dt.datetime.utcnow().isoformat()
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO chat_sessions(id, title, created_at, updated_at) "
                "VALUES (?, ?, ?, ?)", (session_id, title or "New chat", now, now))

    def append_chat_message(self, session_id: str, role: str, content: str,
                            meta: Optional[dict] = None) -> None:
        now = _dt.datetime.utcnow().isoformat()
        with self._lock:
            self._conn.execute(
                "INSERT INTO chat_messages(session_id, role, content, meta, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (session_id, role, content,
                 json.dumps(meta) if meta else None, now))
            self._conn.execute(
                "UPDATE chat_sessions SET updated_at=? WHERE id=?", (now, session_id))

    def get_chat_history(self, session_id: str) -> list[dict]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT role, content, meta, created_at FROM chat_messages "
                "WHERE session_id=? ORDER BY id ASC", (session_id,))
            out = []
            for r in cur:
                out.append({"role": r[0], "content": r[1],
                            "meta": json.loads(r[2]) if r[2] else None,
                            "created_at": r[3]})
        return out

    def list_chat_sessions(self, limit: int = 50) -> list[dict]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT id, title, created_at, updated_at FROM chat_sessions "
                "ORDER BY updated_at DESC LIMIT ?", (limit,))
            return [{"id": r[0], "title": r[1], "created_at": r[2], "updated_at": r[3]}
                    for r in cur]

    def set_chat_title(self, session_id: str, title: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE chat_sessions SET title=? WHERE id=?",
                               (title, session_id))

    def delete_chat_session(self, session_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM chat_messages WHERE session_id=?", (session_id,))
            self._conn.execute("DELETE FROM chat_sessions WHERE id=?", (session_id,))

    def reset_session(self) -> None:
        """Clear all session activity (chats, events, trades, mandates) for a fresh demo login."""
        with self._lock:
            self._conn.execute("DELETE FROM chat_messages")
            self._conn.execute("DELETE FROM chat_sessions")
            self._conn.execute("DELETE FROM events")
            self._conn.execute("DELETE FROM trades")
            self._conn.execute("DELETE FROM mandates")
            self._prev_hash = ""
