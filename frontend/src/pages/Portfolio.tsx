import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { useToast } from "../lib/toast";
import { inr, pct, pnlClass, ago } from "../lib/format";

export function Portfolio() {
  const [holdings, setHoldings] = useState<any[]>([]);
  const [positions, setPositions] = useState<any[]>([]);
  const [orders, setOrders] = useState<any[]>([]);
  const [pending, setPending] = useState<any[]>([]);
  const [margins, setMargins] = useState<any>(null);
  const toast = useToast();

  const refresh = async () => {
    try {
      const [h, p, o, pd, m] = await Promise.all([
        api.broker.holdings(), api.broker.positions(),
        api.broker.orders(), api.orders.pending(), api.broker.margins(),
      ]);
      setHoldings(h); setPositions(p); setOrders(o); setPending(pd); setMargins(m);
    } catch (e) { toast("err", String(e)); }
  };
  useEffect(() => { refresh(); const iv = setInterval(refresh, 8000); return () => clearInterval(iv); }, []);

  const sq = async (side: "BUY" | "SELL", symbol: string, quantity: number, product: string) => {
    if (!confirm(`${side} ${quantity} ${symbol}?`)) return;
    try {
      const r = await api.orders.place({
        symbol, side, quantity, order_type: "MARKET", product,
        reason: `Manual close from Portfolio`,
      });
      toast("ok", `Result: ${r.status}${r.order_id ? ` (${r.order_id})` : ""}${r.reason ? ` — ${r.reason}` : ""}`);
      refresh();
    } catch (e) { toast("err", String(e)); }
  };

  return (
    <>
      <div className="topbar"><h1>Portfolio</h1></div>

      <div className="grid grid-4">
        <div className="card"><div className="metric">
          <div className="metric-label">Total Equity</div>
          <div className="metric-value">{inr(margins?.total_equity || 0, 0)}</div>
        </div></div>
        <div className="card"><div className="metric">
          <div className="metric-label">Cash</div>
          <div className="metric-value small">{inr(margins?.available_cash || 0, 0)}</div>
        </div></div>
        <div className="card"><div className="metric">
          <div className="metric-label">Used Margin</div>
          <div className="metric-value small">{inr(margins?.used_margin || 0, 0)}</div>
        </div></div>
        <div className="card"><div className="metric">
          <div className="metric-label">Pending Confirmations</div>
          <div className="metric-value small">{pending.length}</div>
        </div></div>
      </div>

      {pending.length > 0 && (
        <div className="card mt-3">
          <div className="card-title">Awaiting your confirmation</div>
          {pending.map((p) => <PendingRow key={p.pending_id} p={p} onDone={refresh} />)}
        </div>
      )}

      <div className="card mt-3">
        <div className="card-title">Holdings ({holdings.length})</div>
        {holdings.length === 0 ? <div className="text-dim">No holdings.</div> : (
          <table>
            <thead><tr><th>Symbol</th><th>Qty</th><th>Avg</th><th>LTP</th><th>Value</th><th>P&L</th><th></th></tr></thead>
            <tbody>{holdings.map((h) => (
              <tr key={h.symbol}>
                <td><b>{h.symbol}</b><small>{h.exchange}</small></td>
                <td>{h.quantity}</td>
                <td>{inr(h.average_price)}</td>
                <td>{inr(h.last_price)}</td>
                <td>{inr(h.current_value, 0)}</td>
                <td className={pnlClass(h.pnl)}>{inr(h.pnl)}<small>{pct(h.pnl / h.invested_value * 100)}</small></td>
                <td><button className="ghost" onClick={() => sq("SELL", h.symbol, h.quantity, "CNC")} style={{ color: "var(--red)" }}>sell</button></td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </div>

      <div className="card">
        <div className="card-title">Intraday Positions ({positions.length})</div>
        {positions.length === 0 ? <div className="text-dim">None.</div> : (
          <table>
            <thead><tr><th>Symbol</th><th>Qty</th><th>Avg</th><th>LTP</th><th>P&L</th><th></th></tr></thead>
            <tbody>{positions.map((p) => (
              <tr key={p.symbol}>
                <td><b>{p.symbol}</b><small>{p.product}</small></td>
                <td>{p.quantity}</td>
                <td>{inr(p.average_price)}</td>
                <td>{inr(p.last_price)}</td>
                <td className={pnlClass(p.pnl)}>{inr(p.pnl)}</td>
                <td>
                  {p.quantity > 0
                    ? <button className="ghost" onClick={() => sq("SELL", p.symbol, p.quantity, p.product)}>square off</button>
                    : <button className="ghost" onClick={() => sq("BUY", p.symbol, -p.quantity, p.product)}>buy back</button>}
                </td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </div>

      <div className="card">
        <div className="card-title">Recent Broker Orders</div>
        {orders.length === 0 ? <div className="text-dim">No orders in the current session.</div> : (
          <table>
            <thead><tr><th>ID</th><th>Symbol</th><th>Side</th><th>Qty</th><th>Type</th><th>Price</th><th>Status</th><th>Placed</th></tr></thead>
            <tbody>{orders.slice(0, 50).map((o) => (
              <tr key={o.order_id}>
                <td><small>{o.order_id.slice(0, 12)}</small></td>
                <td>{o.symbol}</td>
                <td>{o.transaction_type}</td>
                <td>{o.filled_quantity || 0}/{o.quantity}</td>
                <td>{o.order_type}</td>
                <td>{inr(o.average_price || o.price)}</td>
                <td>{o.status}</td>
                <td>{ago(o.placed_at)}</td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </div>
    </>
  );
}

function PendingRow({ p, onDone }: { p: any; onDone: () => void }) {
  const toast = useToast();
  return (
    <div className="pending-order">
      <div style={{ fontWeight: 600, fontSize: 15 }}>
        {p.side} {p.quantity} × {p.symbol} ({p.exchange}) — {p.order_type}
        {p.price ? ` @ ₹${p.price}` : ""}
      </div>
      <div className="text-dim text-sm mt-2">
        Source: {p.source} · {p.reason}
      </div>
      {p.warnings?.length > 0 && (
        <div style={{ color: "var(--yellow)" }} className="text-sm mt-2">
          ⚠ {p.warnings.join("; ")}
        </div>
      )}
      <div className="pending-order-actions">
        <button className="primary" onClick={async () => {
          const r = await api.orders.confirm(p.pending_id);
          if (r.status === "placed") toast("ok", "Placed"); else toast("err", r.reason || r.status);
          onDone();
        }}>Confirm & place</button>
        <button onClick={async () => { await api.orders.dismiss(p.pending_id); onDone(); }}>Dismiss</button>
      </div>
    </div>
  );
}
