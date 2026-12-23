import { useEffect, useRef, useState } from "react";
import { createChart, IChartApi, ISeriesApi, LineData, Time } from "lightweight-charts";
import { api } from "../lib/api";
import { useToast } from "../lib/toast";
import { inr, pct, pnlClass, num } from "../lib/format";

const SAMPLE: any = {
  name: "SMA 20/50 Crossover — Nifty leaders",
  universe: ["RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK", "SBIN"],
  exchange: "NSE", interval: "day", product: "CNC",
  entry: { all: [
    { indicator: "close", op: "crosses_above", other_indicator: "sma",
      other_params: { period: 50 } },
    { indicator: "rsi", params: { period: 14 }, op: "<", value: 70 },
  ]},
  exit:  { any: [
    { indicator: "close", op: "crosses_below", other_indicator: "sma",
      other_params: { period: 50 } },
    { indicator: "rsi", params: { period: 14 }, op: ">", value: 80 },
  ]},
  stop_loss_pct: 5, take_profit_pct: 15, trailing_stop_atr: 2.5,
  max_positions: 3,
  position_sizing: { mode: "risk_pct", risk_pct: 1.0, atr_stop_mult: 2.0, max_position_value_pct: 25 },
};

export function Backtest() {
  const [specText, setSpecText] = useState(JSON.stringify(SAMPLE, null, 2));
  const [fromDate, setFromDate] = useState<string>(() => new Date(Date.now() - 365 * 24 * 3600 * 1000 * 2).toISOString().slice(0, 10));
  const [toDate, setToDate] = useState<string>(new Date().toISOString().slice(0, 10));
  const [capital, setCapital] = useState<number>(1_000_000);
  const [result, setResult] = useState<any>(null);
  const [running, setRunning] = useState(false);
  const [saveName, setSaveName] = useState("");
  const [savedStrategies, setSavedStrategies] = useState<any[]>([]);
  const chartRef = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const equity = useRef<ISeriesApi<"Line"> | null>(null);
  const toast = useToast();

  useEffect(() => { refreshList(); }, []);
  const refreshList = async () => { setSavedStrategies(await api.strategies.list()); };

  useEffect(() => {
    if (!result || !chartRef.current) return;
    const c = createChart(chartRef.current, {
      width: chartRef.current.clientWidth, height: 300,
      layout: { background: { color: "#12161f" }, textColor: "#a3a9b7" },
      grid: { vertLines: { color: "#232937" }, horzLines: { color: "#232937" } },
      timeScale: { timeVisible: false },
    });
    const series = c.addLineSeries({ color: "#7c5cff", lineWidth: 2 });
    chart.current = c;
    equity.current = series;

    // Deduplicate by YYYY-MM-DD and sort ascending (required by lightweight-charts)
    const byDate = new Map<string, number>();
    for (const p of result.equity_curve || []) {
      const day = String(p.ts).slice(0, 10);
      if (day) byDate.set(day, p.equity);
    }
    const data: LineData<Time>[] = Array.from(byDate.entries())
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([time, value]) => ({ time: time as Time, value }));
    series.setData(data);
    c.timeScale().fitContent();

    const onResize = () => {
      if (chartRef.current) c.applyOptions({ width: chartRef.current.clientWidth });
    };
    window.addEventListener("resize", onResize);
    return () => {
      window.removeEventListener("resize", onResize);
      c.remove();
      chart.current = null;
      equity.current = null;
    };
  }, [result]);

  const run = async () => {
    let spec: any;
    try { spec = JSON.parse(specText); }
    catch (e) { toast("err", "Bad JSON: " + e); return; }
    setRunning(true);
    try {
      const r = await api.backtest(spec, fromDate, toDate, capital);
      setResult(r);
    } catch (e) { toast("err", String(e)); }
    finally { setRunning(false); }
  };

  const save = async () => {
    if (!saveName.trim()) { toast("err", "Enter a name"); return; }
    try {
      const spec = JSON.parse(specText);
      await api.strategies.save(saveName.trim(), spec);
      toast("ok", "Saved");
      refreshList();
    } catch (e) { toast("err", String(e)); }
  };

  const load = async (name: string) => {
    const s = await api.strategies.get(name);
    setSpecText(JSON.stringify(s.spec, null, 2));
    setSaveName(name);
  };

  const del = async (name: string) => {
    if (!confirm(`Delete ${name}?`)) return;
    await api.strategies.del(name);
    refreshList();
  };

  const m = result?.metrics;

  return (
    <>
      <div className="topbar"><h1>Backtest</h1></div>

      <div className="grid grid-2">
        <div className="card">
          <div className="card-title">Strategy Spec</div>
          <textarea value={specText} onChange={(e) => setSpecText(e.target.value)}
                    style={{ width: "100%", height: 340 }} />
          <div className="field-row mt-3">
            <div><label>From</label><input type="date" value={fromDate} onChange={(e) => setFromDate(e.target.value)} /></div>
            <div><label>To</label><input type="date" value={toDate} onChange={(e) => setToDate(e.target.value)} /></div>
            <div><label>Capital</label>
              <input type="number" value={capital} onChange={(e) => setCapital(parseInt(e.target.value || "0"))} /></div>
          </div>
          <div className="flex gap-2 mt-3">
            <button className="primary" disabled={running} onClick={run}>{running ? "Running…" : "Run backtest"}</button>
            <input placeholder="save as…" value={saveName} onChange={(e) => setSaveName(e.target.value)} style={{ flex: 1 }} />
            <button onClick={save}>Save</button>
          </div>
        </div>

        <div className="card">
          <div className="card-title">Saved strategies</div>
          {savedStrategies.length === 0 ? <div className="text-dim">None yet.</div> : (
            <table>
              <thead><tr><th>Name</th><th>Updated</th><th></th></tr></thead>
              <tbody>{savedStrategies.map((s) => (
                <tr key={s.name}>
                  <td>{s.name}</td>
                  <td>{new Date(s.updated_at).toLocaleString()}</td>
                  <td>
                    <button className="ghost" onClick={() => load(s.name)}>load</button>
                    <button className="ghost" onClick={() => del(s.name)} style={{ color: "var(--red)" }}>del</button>
                  </td>
                </tr>
              ))}</tbody>
            </table>
          )}
        </div>
      </div>

      {result && (
        <>
          {result.warnings?.length > 0 && (
            <div className="banner warn mt-3">
              <b>Backtest warnings:</b>
              <ul style={{ margin: "6px 0 0 20px" }}>{result.warnings.map((w: string, i: number) => <li key={i}>{w}</li>)}</ul>
            </div>
          )}
          <div className="grid grid-4 mt-3">
            <Metric label="Total Return" value={pct(m.total_return_pct)} className={pnlClass(m.total_return_pct)} sub={`from ${inr(m.start_value, 0)}`} />
            <Metric label="CAGR" value={pct(m.cagr_pct)} className={pnlClass(m.cagr_pct)} />
            <Metric label="Sharpe" value={num(m.sharpe)} sub={`Sortino ${num(m.sortino)}`} />
            <Metric label="Max Drawdown" value={pct(m.max_drawdown_pct)} className="neg" sub={`${m.max_drawdown_days}d underwater`} />
            <Metric label="Win Rate" value={pct(m.win_rate_pct)} sub={`${m.num_trades} trades`} />
            <Metric label="Profit Factor" value={num(m.profit_factor)} sub={`Calmar ${num(m.calmar)}`} />
            <Metric label="Total Costs" value={inr(m.total_costs, 0)} sub={`Turnover ${num(m.turnover_ratio)}x`} />
            <Metric label="Volatility" value={pct(m.volatility_pct)} sub={`Exposure ${pct(m.exposure_pct)}`} />
          </div>
          <div className="card mt-3">
            <div className="card-title">Equity Curve</div>
            <div ref={chartRef} style={{ width: "100%", height: 300 }} />
          </div>
          <div className="card mt-3">
            <div className="card-title">Trades ({result.trades.length})</div>
            <div style={{ maxHeight: 300, overflowY: "auto" }}>
              <table>
                <thead><tr>
                  <th>Symbol</th><th>Entry</th><th>Exit</th><th>Qty</th>
                  <th>P&L</th><th>%</th><th>Bars</th><th>Reason</th>
                </tr></thead>
                <tbody>{result.trades.map((t: any, i: number) => (
                  <tr key={i}>
                    <td>{t.symbol}</td>
                    <td>{inr(t.entry_price)}<small>{t.entry_ts?.slice(0, 10)}</small></td>
                    <td>{t.exit_price ? inr(t.exit_price) : "—"}<small>{t.exit_ts?.slice(0, 10)}</small></td>
                    <td>{t.quantity}</td>
                    <td className={pnlClass(t.pnl)}>{inr(t.pnl)}</td>
                    <td className={pnlClass(t.pnl_pct)}>{pct(t.pnl_pct)}</td>
                    <td>{t.holding_bars}</td>
                    <td><small>{t.exit_reason}</small></td>
                  </tr>
                ))}</tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </>
  );
}

function Metric({ label, value, sub, className = "" }:
    { label: string; value: string; sub?: string; className?: string }) {
  return (
    <div className="card"><div className="metric">
      <div className="metric-label">{label}</div>
      <div className={`metric-value small ${className}`}>{value}</div>
      {sub && <div className="metric-sub">{sub}</div>}
    </div></div>
  );
}
