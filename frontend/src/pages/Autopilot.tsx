import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { useToast } from "../lib/toast";
import { inr, ago } from "../lib/format";

export function Autopilot() {
  const [status, setStatus] = useState<any>(null);
  const [strategies, setStrategies] = useState<any[]>([]);
  const [selected, setSelected] = useState("");
  const [selectedSpec, setSelectedSpec] = useState<any>(null);
  const [broker, setBroker] = useState<string>("paper");
  const [live, setLive] = useState(false);
  const [capital, setCapital] = useState(500_000);
  const [maxOrderValue, setMaxOrderValue] = useState(50_000);
  const [maxPositions, setMaxPositions] = useState(5);
  const [maxDailyOrders, setMaxDailyOrders] = useState(10);
  const [maxDailyLoss, setMaxDailyLoss] = useState(5_000);
  const [lifetimeDays, setLifetimeDays] = useState(7);
  const [requireConfirmation, setRequireConfirmation] = useState(true);
  const [consentText, setConsentText] = useState("");
  const [consentAck, setConsentAck] = useState(false);
  const [interval, setInterval] = useState(300);
  const toast = useToast();

  const refresh = async () => {
    const [s, sl] = await Promise.all([api.autopilot.status(), api.strategies.list()]);
    setStatus(s); setStrategies(sl);
    setInterval(s.interval_seconds || 300);
  };
  useEffect(() => { refresh(); const iv = window.setInterval(refresh, 8000); return () => window.clearInterval(iv); }, []);

  useEffect(() => {
    if (!selected) { setSelectedSpec(null); return; }
    api.strategies.get(selected).then((s) => setSelectedSpec(s.spec));
  }, [selected]);

  const createMandate = async () => {
    if (!selected || !selectedSpec) { toast("err", "Pick a strategy"); return; }
    if (!consentAck || !consentText.toUpperCase().includes("I ACKNOWLEDGE")) {
      toast("err", "Consent required — type the acknowledgement phrase and check the box."); return;
    }
    try {
      const ordinal = ((status?.mandate?.ordinal || 0) + 1);
      const r = await api.mandate.create({
        strategy_name: selected,
        capital_allocated: capital,
        max_positions: maxPositions,
        max_daily_orders: maxDailyOrders,
        max_daily_loss: maxDailyLoss,
        max_order_value: maxOrderValue,
        universe: selectedSpec.universe || [],
        broker, product: selectedSpec.product || "CNC",
        live, require_confirmation: requireConfirmation,
        lifetime_days: lifetimeDays, ordinal,
        consent_ack: consentAck, consent_text: consentText,
      });
      toast("ok", `Mandate ${r.id.slice(0, 10)}… created`);
      setConsentAck(false); setConsentText("");
      refresh();
    } catch (e) { toast("err", String(e)); }
  };

  const revokeMandate = async (id: string) => {
    if (!confirm("Revoke this mandate? Autopilot will halt.")) return;
    await api.mandate.revoke(id); toast("ok", "Revoked"); refresh();
  };

  const start = async () => {
    const r = await api.autopilot.start();
    if (r.status === "running") toast("ok", "Autopilot started");
    else toast("err", r.message || r.status);
    refresh();
  };
  const stop = async () => { await api.autopilot.stop(); toast("ok", "Autopilot stopped"); refresh(); };
  const changeInterval = async (s: number) => { await api.autopilot.setInterval(s); toast("ok", `Interval set to ${s}s`); refresh(); };

  const mandate = status?.mandate;

  return (
    <>
      <div className="topbar">
        <h1>Autopilot</h1>
        <div className="flex gap-2 items-center">
          <span className={`pill ${status?.running ? "ok" : "warn"}`}>
            <span className="dot" />{status?.running ? "Running" : "Idle"}
          </span>
          {status?.running
            ? <button className="danger" onClick={stop}>Stop</button>
            : <button className="primary" onClick={start} disabled={!mandate}>Start</button>}
        </div>
      </div>

      {!mandate && (
        <div className="banner warn">
          No active mandate. Create one below — autopilot cannot run without it,
          and every non-paper order requires you to also acknowledge the risk.
        </div>
      )}

      {mandate && (
        <div className="card">
          <div className="card-title">Active mandate</div>
          <div className="grid grid-3">
            <div><div className="metric-label">Strategy</div><b>{mandate.strategy_name}</b></div>
            <div><div className="metric-label">Broker · Mode</div><b>{mandate.broker.toUpperCase()} · {mandate.live ? "LIVE" : "PAPER"}</b></div>
            <div><div className="metric-label">Confirmation</div><b>{mandate.require_confirmation ? "Per-order" : "Auto-place"}</b></div>
            <div><div className="metric-label">Capital</div><b>{inr(mandate.capital_allocated, 0)}</b></div>
            <div><div className="metric-label">Per-order cap</div><b>{inr(mandate.max_order_value, 0)}</b></div>
            <div><div className="metric-label">Daily loss halt</div><b>{inr(mandate.max_daily_loss, 0)}</b></div>
            <div><div className="metric-label">Positions / Orders</div><b>{mandate.max_positions} / {mandate.max_daily_orders}</b></div>
            <div><div className="metric-label">Expires</div><b>{new Date(mandate.expires_at).toLocaleString()}</b></div>
            <div><div className="metric-label">Last scan</div><b>{ago(status.last_scan_at)}</b></div>
          </div>
          <div className="mt-3 flex gap-2">
            <button className="danger" onClick={() => revokeMandate(mandate.id)}>Revoke mandate</button>
            <input type="number" min={30} max={3600} value={interval}
              onChange={(e) => setInterval(parseInt(e.target.value || "300"))} style={{ width: 100 }} />
            <button onClick={() => changeInterval(interval)}>Set interval (s)</button>
          </div>
          {status.last_signals?.length > 0 && (
            <div className="mt-3">
              <div className="card-title">Last scan signals</div>
              <div className="mono text-sm">
                {status.last_signals.map((s: any, i: number) =>
                  <div key={i}>{s.symbol}: {s.side} × {s.qty} → {JSON.stringify(s.result || s.error)}</div>)}
              </div>
            </div>
          )}
        </div>
      )}

      <div className="card">
        <div className="card-title">Create a new mandate</div>
        <div className="grid grid-3">
          <div><label>Strategy</label>
            <select value={selected} onChange={(e) => setSelected(e.target.value)} className="w-full">
              <option value="">— pick one —</option>
              {strategies.map((s) => <option key={s.name} value={s.name}>{s.name}</option>)}
            </select>
          </div>
          <div><label>Broker</label>
            <select value={broker} onChange={(e) => setBroker(e.target.value)} className="w-full">
              <option value="paper">Paper</option>
              <option value="zerodha">Zerodha (LIVE)</option>
              <option value="groww">Groww (LIVE)</option>
            </select>
          </div>
          <div><label>Mode</label>
            <select value={live ? "live" : "paper"} onChange={(e) => setLive(e.target.value === "live")} className="w-full">
              <option value="paper">Paper trades only</option>
              <option value="live">LIVE real-money orders</option>
            </select>
          </div>
          <div><label>Capital (₹)</label><input type="number" value={capital} onChange={(e) => setCapital(parseInt(e.target.value || "0"))} /></div>
          <div><label>Per-order cap (₹)</label><input type="number" value={maxOrderValue} onChange={(e) => setMaxOrderValue(parseInt(e.target.value || "0"))} /></div>
          <div><label>Max positions</label><input type="number" value={maxPositions} onChange={(e) => setMaxPositions(parseInt(e.target.value || "0"))} /></div>
          <div><label>Max orders/day</label><input type="number" value={maxDailyOrders} onChange={(e) => setMaxDailyOrders(parseInt(e.target.value || "0"))} /></div>
          <div><label>Daily loss halt (₹)</label><input type="number" value={maxDailyLoss} onChange={(e) => setMaxDailyLoss(parseInt(e.target.value || "0"))} /></div>
          <div><label>Lifetime (days)</label><input type="number" value={lifetimeDays} min={1} max={30} onChange={(e) => setLifetimeDays(parseInt(e.target.value || "0"))} /></div>
          <div style={{ gridColumn: "span 3" }}>
            <label style={{ display: "flex", alignItems: "center", gap: 8, color: "var(--text)" }}>
              <input type="checkbox" checked={requireConfirmation} onChange={(e) => setRequireConfirmation(e.target.checked)} />
              Require me to confirm every order before it hits the broker (recommended for live).
            </label>
          </div>
          <div style={{ gridColumn: "span 3" }}>
            <label>Consent text (must contain "I acknowledge")</label>
            <textarea value={consentText} onChange={(e) => setConsentText(e.target.value)}
              placeholder="Type: I acknowledge that this is real money, that TradeLab can lose it, and that no returns are guaranteed."
              style={{ minHeight: 60 }} />
          </div>
          <div style={{ gridColumn: "span 3" }}>
            <label style={{ display: "flex", alignItems: "center", gap: 8, color: "var(--text)" }}>
              <input type="checkbox" checked={consentAck} onChange={(e) => setConsentAck(e.target.checked)} />
              I understand this authorizes the autopilot to place {live ? <b style={{ color: "var(--red)" }}>REAL-MONEY</b> : "paper"} orders under the caps above.
            </label>
          </div>
        </div>
        <div className="mt-3">
          <button className="primary" onClick={createMandate}>Create mandate</button>
        </div>
      </div>
    </>
  );
}
