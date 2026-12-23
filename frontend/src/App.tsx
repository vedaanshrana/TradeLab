import { useEffect, useState } from "react";
import { NavLink, Route, Routes, Navigate } from "react-router-dom";
import { useAuth } from "./lib/auth";
import { setToken, api } from "./lib/api";
import { ToastProvider } from "./lib/toast";
import { Dashboard } from "./pages/Dashboard";
import { Chat } from "./pages/Chat";
import { Charts } from "./pages/Charts";
import { Backtest } from "./pages/Backtest";
import { Autopilot } from "./pages/Autopilot";
import { Portfolio } from "./pages/Portfolio";
import { Journal } from "./pages/Journal";
import { Settings } from "./pages/Settings";

const DEMO_USER_KEY = "tradelab_demo_user";

export function App() {
  const { token, ready, error, refresh, setManualToken } = useAuth();
  const [manualInput, setManualInput] = useState("");
  const [demoUser, setDemoUser] = useState<string | null>(() => sessionStorage.getItem(DEMO_USER_KEY));
  const [loginName, setLoginName] = useState("demo@tradelab.in");
  const [loginPass, setLoginPass] = useState("demo1234");
  const [loggingIn, setLoggingIn] = useState(false);
  const [pendingCount, setPendingCount] = useState(0);
  const [systemStatus, setSystemStatus] = useState<any>(null);

  useEffect(() => { setToken(token); }, [token]);

  useEffect(() => {
    if (!token || !demoUser) return;
    const tick = async () => {
      try {
        const pending = await api.orders.pending();
        setPendingCount(pending.length);
        const status = await api.status();
        setSystemStatus(status);
      } catch { /* silently ignore during boot */ }
    };
    tick();
    const iv = setInterval(tick, 8000);
    return () => clearInterval(iv);
  }, [token, demoUser]);

  const handleLogin = async (username: string) => {
    const clean = username.trim() || "demo@tradelab.in";
    setLoggingIn(true);
    try {
      await api.demoReset();
    } catch { /* ignore if backend is resetting */ }
    sessionStorage.setItem(DEMO_USER_KEY, clean);
    setDemoUser(clean);
    setLoggingIn(false);
  };

  const handleLogout = async () => {
    try {
      await api.demoReset();
    } catch { /* ignore */ }
    sessionStorage.removeItem(DEMO_USER_KEY);
    setDemoUser(null);
    setSystemStatus(null);
    setPendingCount(0);
  };

  if (!ready) return <div style={{ padding: 40 }}>Connecting to backend…</div>;
  if (error || !token) {
    const isAuthRequired = error?.includes("403");
    return (
      <div style={{ padding: 40, maxWidth: 600 }}>
        <h1>{isAuthRequired ? "Unlock TradeLab" : "Connect to TradeLab Backend"}</h1>
        <p style={{ color: "var(--text-dim)", margin: "16px 0" }}>
          {isAuthRequired
            ? <>The backend is running. Paste your <code>API_AUTH_TOKEN</code> below to unlock this deployment (or set <code>PUBLIC_HANDSHAKE=true</code> in your deployment environment variables for open demo access).</>
            : <>Could not reach the backend. For local development, start it with <code>python run.py</code> and click Retry.</>}
        </p>
        {!isAuthRequired && <pre>{error || "no token received"}</pre>}
        <div style={{ display: "flex", gap: 8, marginTop: 16 }}>
          <input
            type="password"
            placeholder="Paste API_AUTH_TOKEN"
            value={manualInput}
            onChange={(e) => setManualInput(e.target.value)}
            style={{ flex: 1 }}
          />
          <button className="primary" onClick={() => setManualToken(manualInput)}>
            Unlock
          </button>
          <button onClick={() => refresh()}>Retry</button>
        </div>
      </div>
    );
  }

  if (!demoUser) {
    return (
      <div className="login-shell">
        <div className="login-card">
          <h1>TradeLab</h1>
          <div className="login-sub">Indian Equity Trading Co-Pilot · Portfolio Demo</div>
          <form onSubmit={(e) => { e.preventDefault(); handleLogin(loginName); }}>
            <div className="login-field">
              <label>Username / Email</label>
              <input
                value={loginName}
                onChange={(e) => setLoginName(e.target.value)}
                placeholder="demo@tradelab.in"
                required
              />
            </div>
            <div className="login-field">
              <label>Password (any password for demo)</label>
              <input
                type="password"
                value={loginPass}
                onChange={(e) => setLoginPass(e.target.value)}
                placeholder="••••••••"
                required
              />
            </div>
            <button className="primary w-full" type="submit" disabled={loggingIn}>
              {loggingIn ? "Starting fresh session…" : "Sign In"}
            </button>
          </form>
          <button
            className="w-full mt-2"
            disabled={loggingIn}
            onClick={() => handleLogin("Demo Trader")}
          >
            Quick Demo Login
          </button>
          <p className="text-dim text-sm mt-3" style={{ marginBottom: 0 }}>
            Each new login restores a fresh session (chat history, paper trades, and journal reset).
          </p>
        </div>
      </div>
    );
  }

  const broker = systemStatus?.broker;
  const kill = systemStatus?.kill_switch?.tripped;
  const autopilot = systemStatus?.autopilot?.running;

  return (
    <ToastProvider>
      <div className="app">
        <aside className="sidebar">
          <h1>TradeLab<br /><small>local trading co-pilot</small></h1>
          <NavLink className="nav-link" to="/">Dashboard</NavLink>
          <NavLink className="nav-link" to="/chat">Chat</NavLink>
          <NavLink className="nav-link" to="/charts">Charts</NavLink>
          <NavLink className="nav-link" to="/backtest">Backtest</NavLink>
          <NavLink className="nav-link" to="/autopilot">
            Autopilot {autopilot && <span className="pill ok" style={{ marginLeft: 8, padding: "1px 8px" }}><span className="dot" />on</span>}
          </NavLink>
          <NavLink className="nav-link" to="/portfolio">
            Portfolio {pendingCount > 0 && <span className="badge">{pendingCount}</span>}
          </NavLink>
          <NavLink className="nav-link" to="/journal">Journal</NavLink>
          <NavLink className="nav-link" to="/settings">Settings</NavLink>
          <div style={{ marginTop: "auto", padding: "12px 8px", fontSize: 11, color: "var(--muted)" }}>
            <div>User: <b>{demoUser}</b></div>
            <div>Broker: <b>{broker?.name || "…"}</b></div>
            <div>{broker?.is_paper ? "Paper mode" : "LIVE ORDERS"}</div>
            {kill && <div style={{ color: "var(--red)", marginTop: 6 }}>⚠ Kill switch tripped</div>}
            <button className="w-full mt-2" onClick={handleLogout} style={{ fontSize: 11, padding: "5px 8px" }}>
              Sign out &amp; reset
            </button>
          </div>
        </aside>
        <main className="main">
          <Routes>
            <Route path="/" element={<Dashboard status={systemStatus} />} />
            <Route path="/chat" element={<Chat />} />
            <Route path="/charts" element={<Charts />} />
            <Route path="/backtest" element={<Backtest />} />
            <Route path="/autopilot" element={<Autopilot />} />
            <Route path="/portfolio" element={<Portfolio />} />
            <Route path="/journal" element={<Journal />} />
            <Route path="/settings" element={<Settings />} />
            <Route path="*" element={<Navigate to="/" />} />
          </Routes>
        </main>
      </div>
    </ToastProvider>
  );
}
