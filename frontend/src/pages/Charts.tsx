import { useEffect, useRef, useState } from "react";
import { createChart, IChartApi, ISeriesApi, LineData, CandlestickData, Time } from "lightweight-charts";
import { api } from "../lib/api";
import { useToast } from "../lib/toast";
import { inr, pct, pnlClass } from "../lib/format";

const INDICATORS = ["sma", "ema", "rsi", "macd", "bollinger", "atr", "adx",
                    "supertrend", "vwap", "obv"];

export function Charts() {
  const [symbol, setSymbol] = useState("RELIANCE");
  const [days, setDays] = useState(365);
  const [interval, setInterval] = useState("day");
  const [overlay, setOverlay] = useState("sma");
  const [overlayParams, setOverlayParams] = useState("{\"period\":50}");
  const [quote, setQuote] = useState<any>(null);
  const chartRef = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const candles = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const overlaySeries = useRef<ISeriesApi<"Line"> | null>(null);
  const toast = useToast();

  useEffect(() => {
    if (!chartRef.current) return;
    chart.current = createChart(chartRef.current, {
      width: chartRef.current.clientWidth, height: 400,
      layout: { background: { color: "#12161f" }, textColor: "#a3a9b7" },
      grid: { vertLines: { color: "#232937" }, horzLines: { color: "#232937" } },
      timeScale: { timeVisible: interval !== "day", secondsVisible: false },
      rightPriceScale: { borderColor: "#232937" },
    });
    candles.current = chart.current.addCandlestickSeries({
      upColor: "#22c55e", downColor: "#ef4444",
      borderUpColor: "#22c55e", borderDownColor: "#ef4444",
      wickUpColor: "#22c55e", wickDownColor: "#ef4444",
    });
    const onResize = () => {
      if (chart.current && chartRef.current)
        chart.current.applyOptions({ width: chartRef.current.clientWidth });
    };
    window.addEventListener("resize", onResize);
    return () => { window.removeEventListener("resize", onResize); chart.current?.remove(); chart.current = null; };
  }, []);

  const load = async () => {
    try {
      const [h, q] = await Promise.all([
        api.market.history(symbol, days, interval),
        api.market.quote(symbol).catch(() => null),
      ]);
      setQuote(q);
      const data: CandlestickData<Time>[] = h.bars.map((b: any) => ({
        time: (b.ts.slice(0, 10)) as Time, open: b.open, high: b.high, low: b.low, close: b.close,
      }));
      candles.current?.setData(data);
      chart.current?.timeScale().fitContent();
      await loadOverlay(h.bars);
    } catch (e) { toast("err", String(e)); }
  };

  const loadOverlay = async (bars?: any[]) => {
    if (!overlay) return;
    try {
      let params: any = {};
      try { params = JSON.parse(overlayParams || "{}"); } catch { params = {}; }
      const ind = await api.market.indicator(symbol, overlay, params, days);
      if (overlaySeries.current) chart.current?.removeSeries(overlaySeries.current);
      overlaySeries.current = chart.current!.addLineSeries({ color: "#7c5cff", lineWidth: 2 });
      const col = Object.keys(ind.series[0] || {}).find((k) => k !== "ts") || overlay;
      const data: LineData<Time>[] = ind.series
        .filter((s: any) => s[col] != null)
        .map((s: any) => ({ time: s.ts.slice(0, 10) as Time, value: s[col] }));
      overlaySeries.current.setData(data);
    } catch (e) { /* overlay is optional */ }
  };

  useEffect(() => { load(); }, []);

  const placeManualOrder = async (side: "BUY" | "SELL") => {
    const qtyStr = prompt(`Quantity to ${side}?`, "1");
    if (!qtyStr) return;
    const qty = parseInt(qtyStr, 10);
    if (!qty || qty < 1) return;
    try {
      const r = await api.orders.place({
        symbol, side, quantity: qty, order_type: "MARKET", product: "CNC",
        reason: `manual ${side} from chart`,
      });
      if (r.status === "placed") toast("ok", `Placed: ${r.order_id}`);
      else if (r.status === "pending_confirmation") toast("ok", "Queued — confirm in Portfolio");
      else toast("err", r.reason || r.status);
    } catch (e) { toast("err", String(e)); }
  };

  return (
    <>
      <div className="topbar">
        <h1>Charts</h1>
      </div>
      <div className="card">
        <div className="field-row">
          <div><label>Symbol</label><input value={symbol} onChange={(e) => setSymbol(e.target.value.toUpperCase())} /></div>
          <div><label>Interval</label>
            <select value={interval} onChange={(e) => setInterval(e.target.value)}>
              <option value="day">Daily</option>
              <option value="60minute">1h</option>
              <option value="15minute">15m</option>
              <option value="5minute">5m</option>
              <option value="minute">1m</option>
            </select>
          </div>
          <div><label>Days</label>
            <input type="number" value={days} onChange={(e) => setDays(parseInt(e.target.value || "0") || 0)} />
          </div>
          <div><label>Overlay</label>
            <select value={overlay} onChange={(e) => setOverlay(e.target.value)}>
              <option value="">— none —</option>
              {INDICATORS.map((n) => <option key={n} value={n}>{n.toUpperCase()}</option>)}
            </select>
          </div>
          <div><label>Overlay params (JSON)</label>
            <input value={overlayParams} onChange={(e) => setOverlayParams(e.target.value)} />
          </div>
          <div style={{ display: "flex", alignItems: "flex-end" }}>
            <button className="primary" onClick={load}>Load</button>
          </div>
        </div>
      </div>

      {quote && (
        <div className="grid grid-4 mt-3">
          <div className="card"><div className="metric">
            <div className="metric-label">Last Price</div>
            <div className="metric-value">{inr(quote.last_price)}</div>
            {quote.close && <div className={`metric-sub ${pnlClass(quote.last_price - quote.close)}`}>
              {pct((quote.last_price / quote.close - 1) * 100)}
            </div>}
          </div></div>
          <div className="card"><div className="metric">
            <div className="metric-label">Day Range</div>
            <div className="metric-value small">{inr(quote.low)} – {inr(quote.high)}</div>
            <div className="metric-sub">Open {inr(quote.open)}</div>
          </div></div>
          <div className="card"><div className="metric">
            <div className="metric-label">Volume</div>
            <div className="metric-value small">{quote.volume?.toLocaleString("en-IN") || "—"}</div>
          </div></div>
          <div className="card">
            <div className="metric-label mb-2">Manual order</div>
            <div className="flex gap-2">
              <button className="primary" style={{ flex: 1 }} onClick={() => placeManualOrder("BUY")}>Buy</button>
              <button className="danger" style={{ flex: 1 }} onClick={() => placeManualOrder("SELL")}>Sell</button>
            </div>
            <div className="text-dim text-sm mt-2">Goes through risk engine.</div>
          </div>
        </div>
      )}

      <div className="card mt-3">
        <div ref={chartRef} className="chart-container" />
      </div>
    </>
  );
}
