import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { useToast } from "../lib/toast";
import { inr, pct, pnlClass, ago } from "../lib/format";

const EVENT_KINDS = ["", "risk_decision", "order", "mandate", "autopilot",
                     "book_snapshot", "equity"];

export function Journal() {
  const [tab, setTab] = useState<"trades" | "events">("trades");
  const [trades, setTrades] = useState<any[]>([]);
  const [events, setEvents] = useState<any[]>([]);
  const [kind, setKind] = useState<string>("");
  const [verify, setVerify] = useState<any>(null);
  const toast = useToast();

  const refresh = async () => {
    try {
      if (tab === "trades") setTrades(await api.journal.trades(500));
      else setEvents(await api.journal.events(kind || undefined, 200));
    } catch (e) { toast("err", String(e)); }
  };
  useEffect(() => { refresh(); }, [tab, kind]);

  const runVerify = async () => {
    const v = await api.journal.verify();
    setVerify(v);
    toast(v.ok ? "ok" : "err", v.ok ? "Journal hash-chain OK" : `Chain broken at id ${v.first_broken_id}`);
  };

  return (
    <>
      <div className="topbar">
        <h1>Journal</h1>
        <div className="flex gap-2 items-center">
          <button onClick={runVerify}>Verify hash-chain</button>
          {verify && <span className={`pill ${verify.ok ? "ok" : "warn"}`}>{verify.ok ? "OK" : "BROKEN"}</span>}
        </div>
      </div>

      <div className="flex gap-2 mb-3">
        <button className={tab === "trades" ? "primary" : ""} onClick={() => setTab("trades")}>Trades</button>
        <button className={tab === "events" ? "primary" : ""} onClick={() => setTab("events")}>All events</button>
        {tab === "events" && (
          <select value={kind} onChange={(e) => setKind(e.target.value)}>
            {EVENT_KINDS.map((k) => <option key={k} value={k}>{k || "all"}</option>)}
          </select>
        )}
      </div>

      {tab === "trades" && (
        <div className="card">
          {trades.length === 0 ? <div className="text-dim">No trades yet.</div> : (
            <table>
              <thead><tr>
                <th>When</th><th>Broker</th><th>Symbol</th><th>Side</th>
                <th>Qty</th><th>Price</th><th>Cost</th><th>P&L</th><th>Reason</th>
              </tr></thead>
              <tbody>{trades.map((t) => (
                <tr key={t.id}>
                  <td><small>{ago(t.entry_ts)}</small></td>
                  <td>{t.broker}</td>
                  <td>{t.symbol}</td>
                  <td>{t.side}</td>
                  <td>{t.quantity}</td>
                  <td>{inr(t.entry_price)}</td>
                  <td><small>{inr(t.costs, 2)}</small></td>
                  <td className={pnlClass(t.pnl)}>{t.pnl != null ? inr(t.pnl) : "—"}</td>
                  <td><small>{t.reason}</small></td>
                </tr>
              ))}</tbody>
            </table>
          )}
        </div>
      )}

      {tab === "events" && (
        <div className="card">
          {events.length === 0 ? <div className="text-dim">No events.</div> : events.map((e) => (
            <div key={e.id} style={{ padding: "8px 0", borderBottom: "1px solid var(--border)" }}>
              <div className="flex justify-between">
                <div><b>{e.kind}</b> · <span className="text-dim">{e.broker || "—"}</span></div>
                <div className="text-dim text-sm">{new Date(e.ts).toLocaleString()}</div>
              </div>
              <details style={{ marginTop: 4 }}>
                <summary style={{ cursor: "pointer", fontSize: 12, color: "var(--text-dim)" }}>details</summary>
                <pre style={{ fontSize: 11, marginTop: 6 }}>{JSON.stringify(e.payload, null, 2)}</pre>
              </details>
            </div>
          ))}
        </div>
      )}
    </>
  );
}
