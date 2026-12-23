/**
 * Backend API client. Every request carries the bearer token from the
 * loopback handshake. No cookies, no third-party origins.
 */

let cachedToken: string | null = null;
export function setToken(t: string | null) { cachedToken = t; }

async function req<T>(
  path: string,
  init: RequestInit = {},
  ret: "json" | "text" = "json"
): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(init.headers as Record<string, string> | undefined),
  };
  if (cachedToken) headers["Authorization"] = `Bearer ${cachedToken}`;
  const r = await fetch(path, { ...init, headers, credentials: "omit" });
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`;
    try { const body = await r.json(); msg = body.detail || body.error || msg; } catch {}
    throw new Error(msg);
  }
  return (ret === "json" ? r.json() : r.text()) as Promise<T>;
}

export const api = {
  status:    () => req<any>("/api/system/status"),
  demoReset: () => req<any>("/api/demo/reset", { method: "POST" }),
  settings:  () => req<any>("/api/settings"),
  updateSettings: (p: any) => req<any>("/api/settings",
                     { method: "PUT", body: JSON.stringify(p) }),

  broker: {
    info:      () => req<any>("/api/broker/info"),
    margins:   () => req<any>("/api/broker/margins"),
    positions: () => req<any[]>("/api/broker/positions"),
    holdings:  () => req<any[]>("/api/broker/holdings"),
    orders:    () => req<any[]>("/api/broker/orders"),
    zerodhaLoginUrl: () => req<{ url: string }>("/api/broker/zerodha/login-url"),
    zerodhaFinish:   (request_token: string) =>
      req<any>("/api/broker/zerodha/finish-login",
        { method: "POST", body: JSON.stringify({ request_token }) }),
    paperReset: (capital?: number) =>
      req<any>(`/api/broker/paper/reset${capital ? `?initial_capital=${capital}` : ""}`,
        { method: "POST" }),
  },

  market: {
    quote:      (symbol: string, exchange = "NSE") =>
      req<any>(`/api/market/quote?symbol=${encodeURIComponent(symbol)}&exchange=${exchange}`),
    history:    (symbol: string, days = 365, interval = "day", exchange = "NSE") =>
      req<any>(`/api/market/history?symbol=${encodeURIComponent(symbol)}&exchange=${exchange}&interval=${interval}&days=${days}`),
    indicator:  (symbol: string, indicator: string, params: any = {}, days = 365, exchange = "NSE") =>
      req<any>(`/api/market/indicators?symbol=${encodeURIComponent(symbol)}&indicator=${indicator}&exchange=${exchange}&days=${days}&params_json=${encodeURIComponent(JSON.stringify(params))}`),
  },

  strategies: {
    list:   () => req<any[]>("/api/strategies"),
    get:    (name: string) => req<any>(`/api/strategies/${encodeURIComponent(name)}`),
    save:   (name: string, spec: any) =>
      req<any>("/api/strategies",
        { method: "POST", body: JSON.stringify({ name, spec }) }),
    del:    (name: string) => req<any>(`/api/strategies/${encodeURIComponent(name)}`, { method: "DELETE" }),
  },

  backtest: (spec: any, from_date?: string, to_date?: string, initial_capital = 1_000_000) =>
    req<any>("/api/backtest",
      { method: "POST", body: JSON.stringify({ spec, from_date, to_date, initial_capital }) }),

  journal: {
    trades: (limit = 200) => req<any[]>(`/api/journal/trades?limit=${limit}`),
    events: (kind?: string, limit = 100) =>
      req<any[]>(`/api/journal/events?limit=${limit}${kind ? `&kind=${kind}` : ""}`),
    verify: () => req<any>("/api/journal/verify"),
  },

  mandate: {
    create:   (p: any) => req<any>("/api/mandate",
                { method: "POST", body: JSON.stringify(p) }),
    active:   () => req<any>("/api/mandate/active"),
    all:      () => req<any[]>("/api/mandate/all"),
    revoke:   (id: string, reason = "user") =>
      req<any>(`/api/mandate/${id}/revoke?reason=${reason}`, { method: "POST" }),
  },

  risk: {
    status: () => req<any>("/api/risk/status"),
    trip:   (reason: string) =>
      req<any>(`/api/risk/kill-switch/trip?reason=${encodeURIComponent(reason)}`, { method: "POST" }),
    reset:  () => req<any>("/api/risk/kill-switch/reset", { method: "POST" }),
  },

  autopilot: {
    status: () => req<any>("/api/autopilot/status"),
    start:  () => req<any>("/api/autopilot/start", { method: "POST" }),
    stop:   (reason = "user") =>
      req<any>(`/api/autopilot/stop?reason=${reason}`, { method: "POST" }),
    setInterval: (seconds: number) =>
      req<any>("/api/autopilot/interval",
        { method: "PUT", body: JSON.stringify({ interval_seconds: seconds }) }),
  },

  orders: {
    place:  (p: any) => req<any>("/api/orders", { method: "POST", body: JSON.stringify(p) }),
    pending: () => req<any[]>("/api/orders/pending"),
    confirm: (pid: string) => req<any>(`/api/orders/pending/${pid}/confirm`, { method: "POST" }),
    dismiss: (pid: string) => req<any>(`/api/orders/pending/${pid}`, { method: "DELETE" }),
    cancel:  (id: string) => req<any>(`/api/orders/${id}`, { method: "DELETE" }),
  },

  chat: {
    newSession: (title: string) =>
      req<{ session_id: string; title: string }>(`/api/chat/sessions?title=${encodeURIComponent(title)}`,
        { method: "POST" }),
    sessions: () => req<any[]>("/api/chat/sessions"),
    history:  (sid: string) => req<{ messages: any[] }>(`/api/chat/sessions/${sid}`),
    del:      (sid: string) => req<any>(`/api/chat/sessions/${sid}`, { method: "DELETE" }),
    sseTicket:() => req<{ ticket: string }>("/api/chat/sse-ticket", { method: "POST" }),
  },
};

/**
 * Stream SSE events from /api/chat/sessions/{sid}/stream using fetch() so we
 * can send the Bearer token header and surface HTTP error details cleanly.
 */
export async function openChatStream(
  sid: string, message: string,
  onEvent: (kind: string, data: any) => void, onDone: () => void
): Promise<void> {
  const headers: Record<string, string> = {};
  if (cachedToken) headers["Authorization"] = `Bearer ${cachedToken}`;
  const url = `/api/chat/sessions/${sid}/stream?message=${encodeURIComponent(message)}`;
  const res = await fetch(url, { headers, credentials: "omit" });
  if (!res.ok) {
    let detail = `Chat request failed (${res.status})`;
    try {
      const body = await res.json();
      if (body?.detail) detail = body.detail;
    } catch { /* ignore */ }
    onEvent("error", { message: detail });
    onDone();
    return;
  }
  if (!res.body) {
    onEvent("error", { message: "Empty response stream from server." });
    onDone();
    return;
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop() ?? "";
      for (const frame of frames) {
        let evType = "message";
        const dataLines: string[] = [];
        for (const line of frame.split(/\r?\n/)) {
          if (line.startsWith("event:")) evType = line.slice(6).trim();
          else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
        }
        if (!dataLines.length) continue;
        if (evType === "end") {
          onDone();
          return;
        }
        try {
          onEvent(evType, JSON.parse(dataLines.join("\n")));
        } catch { /* ignore malformed frame */ }
      }
    }
  } finally {
    onDone();
  }
}
