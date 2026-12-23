import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { inr, pct, pnlClass, ago } from "../lib/format";
import { useToast } from "../lib/toast";

export function Dashboard({ status }: { status: any }) {
  const [margins, setMargins] = useState<any>(null);
  const [positions, setPositions] = useState<any[]>([]);
  const [holdings, setHoldings] = useState<any[]>([]);
  const [pending, setPending] = useState<any[]>([]);
  const [risk, setRisk] = useState<any>(null);
  const toast = useToast();

  const refresh = async () => {
    try {
      const [m, p, h, pd, r] = await Promise.all([
        api.broker.margins(), api.broker.positions(), api.broker.holdings(),
        api.orders.pending(), api.risk.status(),
      ]);
      setMargins(m); setPositions(p); setHoldings(h); setPending(pd); setRisk(r);
    } catch (e) { toast("err", String(e)); }
  };

  useEffect(() => { refresh(); const iv = setInterval(refresh, 10000); return () => clearInterval(iv); }, []);

  const confirmOrder = async (pid: string) => {
    try { const r = await api.orders.confirm(pid); toast("ok", `Placed: ${r.order_id || "ok"}`); refresh(); }
    catch (e) { toast("err", String(e)); }
  };
  const dismissOrder = async (pid: string) => {
    try { await api.orders.dismiss(pid); toast("ok", "Dismissed"); refresh(); }
    catch (e) { toast("err", String(e)); }
  };
  const tripKill = async () => {
    if (!confirm("Trip the kill switch? All autopilot activity halts immediately.")) return;
    await api.risk.trip("manual"); toast("ok", "Kill switch tripped"); refresh();
  };
  const resetKill = async () => { await api.risk.reset(); toast("ok", "Kill switch reset"); refresh(); };

  const totalHoldings = holdings.reduce((s, h) => s + h.current_value, 0);
  const totalHoldingPnL = holdings.reduce((s, h) => s + h.pnl, 0);
  const totalPositionPnL = positions.reduce((s, p) => s + p.pnl, 0);
  const equity = margins?.total_equity || 0;

  return (
    <>
      <div className="topbar">
        <div>
          <h1>Dashboard</h1>
          <div className="text-dim text-sm mt-2">
            {status?.broker?.name?.toUpperCase()} · {status?.broker?.is_paper ? "PAPER" : "LIVE"} · {status?.broker?.message || ""}
          </div>
        </div>
        <div className="flex gap-2 items-center">
          <span className={`pill ${status?.broker?.is_paper ? "paper" : "live"}`}>
            <span className="dot" />{status?.broker?.is_paper ? "Paper Mode" : "Live Trading"}
          </span>
          {risk?.kill_switch?.tripped ? (
            <button className="danger" onClick={resetKill}>Reset Kill Switch</button>
          ) : (
            <button onClick={tripKill}>Trip Kill Switch</button>
          )}
        </div>
      </div>

      {risk?.kill_switch?.tripped && (
        <div className="banner err">
          <b>KILL SWITCH TRIPPED</b> — {risk.kill_switch.reason}. Autopilot cannot run
          until you reset it. Any active mandate is still valid.
        </div>
      )}

      {pending.length > 0 && (
        <div className="card">
          <div className="card-title">Pending Live Orders — awaiting your confirmation</div>
          {pending.map((p) => (
            <div className="pending-order" key={p.pending_id}>
              <div style={{ fontSize: 15, fontWeight: 600 }}>
                {p.side} {p.quantity} × {p.symbol} ({p.exchange}) — {p.order_type}
                {p.price ? ` @ ₹${p.price}` : ""}
              </div>
              <div className="text-dim text-sm mt-2">
                Source: {p.source} · Reason: {p.reason}
              </div>
              {p.warnings?.length > 0 && (
                <div className="text-sm mt-2" style={{ color: "var(--yellow)" }}>
                  ⚠ {p.warnings.join("; ")}
                </div>
              )}
              <div className="pending-order-actions">
                <button className="primary" onClick={() => confirmOrder(p.pending_id)}>Confirm & place</button>
                <button onClick={() => dismissOrder(p.pending_id)}>Dismiss</button>
              </div>
            </div>
          ))}
        </div>
      )}

      <div className="grid grid-4">
        <div className="card"><div className="metric">
          <div className="metric-label">Total Equity</div>
          <div className="metric-value">{inr(equity, 0)}</div>
          <div className="metric-sub">Cash: {inr(margins?.available_cash || 0, 0)}</div>
        </div></div>
        <div className="card"><div className="metric">
          <div className="metric-label">Holdings P&L</div>
          <div className={`metric-value ${pnlClass(totalHoldingPnL)}`}>{inr(totalHoldingPnL, 0)}</div>
          <div className="metric-sub">{holdings.length} position(s), {inr(totalHoldings, 0)}</div>
        </div></div>
        <div className="card"><div className="metric">
          <div className="metric-label">Intraday P&L</div>
          <div className={`metric-value ${pnlClass(totalPositionPnL)}`}>{inr(totalPositionPnL, 0)}</div>
          <div className="metric-sub">{positions.length} position(s)</div>
        </div></div>
        <div className="card"><div className="metric">
          <div className="metric-label">Day Trades</div>
          <div className="metric-value">{risk?.day_stats?.orders || 0}</div>
          <div className="metric-sub">
            Realized: {inr(risk?.day_stats?.realized_pnl || 0, 0)}
            {risk?.day_stats?.consecutive_losses > 0 && <> · {risk.day_stats.consecutive_losses} loss streak</>}
          </div>
        </div></div>
      </div>

      <div className="grid grid-2 mt-3">
        <div className="card">
          <div className="card-title">Holdings (Delivery)</div>
          {holdings.length === 0 ? <div className="text-dim">No holdings yet.</div> : (
            <table>
              <thead><tr><th>Symbol</th><th>Qty</th><th>Avg</th><th>LTP</th><th>P&L</th></tr></thead>
              <tbody>{holdings.map((h) => (
                <tr key={h.symbol}>
                  <td><b>{h.symbol}</b><small>{h.exchange}</small></td>
                  <td>{h.quantity}</td>
                  <td>{inr(h.average_price)}</td>
                  <td>{inr(h.last_price)}</td>
                  <td className={pnlClass(h.pnl)}>{inr(h.pnl)}<small>{pct(h.pnl / h.invested_value * 100)}</small></td>
                </tr>
              ))}</tbody>
            </table>
          )}
        </div>
        <div className="card">
          <div className="card-title">Intraday Positions</div>
          {positions.length === 0 ? <div className="text-dim">No open intraday positions.</div> : (
            <table>
              <thead><tr><th>Symbol</th><th>Qty</th><th>Avg</th><th>LTP</th><th>P&L</th></tr></thead>
              <tbody>{positions.map((p) => (
                <tr key={p.symbol}>
                  <td><b>{p.symbol}</b><small>{p.product}</small></td>
                  <td>{p.quantity}</td>
                  <td>{inr(p.average_price)}</td>
                  <td>{inr(p.last_price)}</td>
                  <td className={pnlClass(p.pnl)}>{inr(p.pnl)}</td>
                </tr>
              ))}</tbody>
            </table>
          )}
        </div>
      </div>

      {status?.autopilot && (
        <div className="card mt-3">
          <div className="card-title">Autopilot</div>
          <div className="flex gap-3">
            <div><span className="text-dim">State: </span><b>{status.autopilot.state}</b></div>
            <div><span className="text-dim">Interval: </span>{status.autopilot.interval_seconds}s</div>
            <div><span className="text-dim">Last scan: </span>{ago(status.autopilot.last_scan_at)}</div>
            {status.autopilot.mandate && (
              <div><span className="text-dim">Mandate: </span>{status.autopilot.mandate.strategy_name}
                {status.autopilot.mandate.live ? " (LIVE)" : " (paper)"}</div>
            )}
          </div>
        </div>
      )}
    </>
  );
}
