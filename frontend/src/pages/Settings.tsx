import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { useToast } from "../lib/toast";

export function Settings() {
  const [s, setS] = useState<any>(null);
  const [zLogin, setZLogin] = useState("");
  const [zToken, setZToken] = useState("");
  const [dirty, setDirty] = useState<any>({});
  const toast = useToast();

  const refresh = async () => setS(await api.settings());
  useEffect(() => { refresh(); }, []);

  const set = (key: string, val: any) => setDirty((d: any) => ({ ...d, [key]: val }));

  const save = async () => {
    try { await api.updateSettings(dirty); setDirty({}); toast("ok", "Saved"); refresh(); }
    catch (e) { toast("err", String(e)); }
  };

  const zerodhaLogin = async () => {
    try {
      const r = await api.broker.zerodhaLoginUrl();
      setZLogin(r.url);
      window.open(r.url, "_blank");
    } catch (e) { toast("err", String(e)); }
  };
  const zerodhaFinish = async () => {
    try { await api.broker.zerodhaFinish(zToken); toast("ok", "Zerodha connected"); refresh(); }
    catch (e) { toast("err", String(e)); }
  };
  const paperReset = async () => {
    if (!confirm("Reset paper account? All paper trades and cash reset to initial capital.")) return;
    await api.broker.paperReset(); toast("ok", "Paper reset"); refresh();
  };

  if (!s) return <div>Loading…</div>;

  const g = (path: string, fallback?: any) => {
    if (path in dirty) return dirty[path];
    const parts = path.split(".");
    let v: any = s;
    for (const p of parts) v = v?.[p];
    return v ?? fallback ?? "";
  };

  return (
    <>
      <div className="topbar">
        <h1>Settings</h1>
        <div className="flex gap-2">
          <button className="primary" disabled={Object.keys(dirty).length === 0} onClick={save}>
            Save changes ({Object.keys(dirty).length})
          </button>
        </div>
      </div>

      <div className="banner warn">
        <b>API keys &amp; secrets are read-only here for security.</b> Configure
        <code> LLM_API_KEY</code>, <code>ZERODHA_*</code>, and <code>GROWW_*</code> in
        your server <code>.env</code> or deployment environment variables — never
        from the browser UI.
      </div>

      <div className="card">
        <div className="card-title">LLM Provider</div>
        <div className="grid grid-3">
          <div><label>Provider</label>
            <select value={g("llm.provider")} onChange={(e) => set("llm_provider", e.target.value)}>
              <option>groq</option><option>anthropic</option><option>openai</option>
              <option>openrouter</option><option>deepseek</option>
              <option>gemini</option><option>ollama</option>
            </select>
          </div>
          <div><label>Model</label>
            <input value={g("llm.model")} onChange={(e) => set("llm_model", e.target.value)} /></div>
          <div><label>Temperature</label>
            <input type="number" step="0.1" min="0" max="2" value={g("llm.temperature", 0.2)}
              onChange={(e) => set("llm_temperature", parseFloat(e.target.value))} /></div>
          <div><label>API Key Status</label>
            <input readOnly value={s.llm?.api_key ? "Configured via environment" : "Not configured"} /></div>
          <div style={{ gridColumn: "span 2" }}><label>Base URL (optional)</label>
            <input value={g("llm.base_url", "")} onChange={(e) => set("llm_base_url", e.target.value)} /></div>
        </div>
      </div>

      <div className="card">
        <div className="card-title">Broker</div>
        <div className="grid grid-3">
          <div style={{ gridColumn: "span 3" }}><label>Active broker</label>
            <select value={g("broker.active")} onChange={(e) => set("broker", e.target.value)}>
              <option value="paper">paper (simulator)</option>
              <option value="zerodha">zerodha (LIVE)</option>
              <option value="groww">groww (LIVE)</option>
            </select>
          </div>
          <div><label>Zerodha Key Status</label>
            <input readOnly value={s.broker?.zerodha_api_key ? "Configured via environment" : "Not configured"} /></div>
          <div><label>Groww Key Status</label>
            <input readOnly value={s.broker?.groww_api_key ? "Configured via environment" : "Not configured"} /></div>
          <div>
            <label>Zerodha daily login</label>
            <button onClick={zerodhaLogin} style={{ width: "100%" }}>Open Zerodha login</button>
          </div>
          <div style={{ gridColumn: "span 2" }}>
            <label>Paste ?request_token=… after logging in</label>
            <input value={zToken} onChange={(e) => setZToken(e.target.value)} placeholder="request_token" />
          </div>
          <div><label>&nbsp;</label>
            <button onClick={zerodhaFinish} disabled={!zToken} style={{ width: "100%" }}>Finish login</button>
          </div>
        </div>
        <div className="mt-3">
          <button onClick={paperReset}>Reset paper account</button>
        </div>
      </div>

      <div className="card">
        <div className="card-title">Risk Controls (HARD limits)</div>
        <div className="grid grid-3">
          <NumField label="Max order value (₹)" value={g("risk.max_order_value")}
            onChange={(v) => set("risk_max_order_value", v)} />
          <NumField label="Max daily loss (₹)" value={g("risk.max_daily_loss")}
            onChange={(v) => set("risk_max_daily_loss", v)} />
          <NumField label="Max daily orders" value={g("risk.max_daily_orders")}
            onChange={(v) => set("risk_max_daily_orders", v)} />
          <NumField label="Max positions" value={g("risk.max_positions")}
            onChange={(v) => set("risk_max_positions", v)} />
          <NumField label="Max position % of equity" value={g("risk.max_position_value_pct")}
            onChange={(v) => set("risk_max_position_value_pct", v)} />
          <NumField label="Consecutive-loss halt" value={g("risk.max_consecutive_losses")}
            onChange={(v) => set("risk_max_consecutive_losses", v)} />
          <NumField label="Max drawdown halt (%)" value={g("risk.max_drawdown_halt_pct")}
            onChange={(v) => set("risk_max_drawdown_halt_pct", v)} />
          <NumField label="Min price (₹, penny filter)" value={g("risk.min_price")}
            onChange={(v) => set("risk_min_price", v)} />
          <div><label>Banned symbols (comma-sep)</label>
            <input onChange={(e) => set("risk_banned_symbols", e.target.value)}
              placeholder={(s.risk?.banned_symbols || []).join(",")} /></div>
          <div style={{ gridColumn: "span 3" }}>
            <label style={{ display: "flex", alignItems: "center", gap: 8, color: "var(--text)" }}>
              <input type="checkbox"
                checked={g("risk.require_live_confirmation", true)}
                onChange={(e) => set("risk_require_live_confirmation", e.target.checked)} />
              Require me to confirm every LIVE order — even under an autopilot mandate
              (strongly recommended, especially in the first weeks).
            </label>
          </div>
        </div>
      </div>

      <div className="card">
        <div className="card-title">Autopilot</div>
        <div className="grid grid-3">
          <NumField label="Scan interval (seconds)" value={g("autopilot.interval_seconds")}
            onChange={(v) => set("autopilot_interval_seconds", v)} />
          <div><label>&nbsp;</label>
            <label style={{ display: "flex", alignItems: "center", gap: 8, color: "var(--text)" }}>
              <input type="checkbox" checked={g("autopilot.use_llm_review", true)}
                onChange={(e) => set("autopilot_use_llm_review", e.target.checked)} />
              LLM reviews each signal before it enters the risk engine.
            </label>
          </div>
        </div>
      </div>
    </>
  );
}

function NumField({ label, value, onChange }:
    { label: string; value: any; onChange: (v: number) => void }) {
  return (
    <div><label>{label}</label>
      <input type="number" value={value ?? 0} onChange={(e) => onChange(parseFloat(e.target.value || "0"))} />
    </div>
  );
}
