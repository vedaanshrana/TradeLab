import { createContext, useContext, useEffect, useState, type ReactNode } from "react";

/**
 * The backend hands out its bearer token via GET /handshake, which is
 * loopback-only. We cache it in memory for the SPA session — never in
 * localStorage — so closing the browser evicts it.
 */
type AuthState = {
  token: string | null;
  ready: boolean;
  error: string | null;
  refresh: () => Promise<void>;
  setManualToken: (tok: string) => void;
};

const Ctx = createContext<AuthState>({
  token: null, ready: false, error: null, refresh: async () => {}, setManualToken: () => {},
});

export function AuthProvider({ children }: { children: ReactNode }) {
  const [token, setToken] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const setManualToken = (tok: string) => {
    const trimmed = tok.trim();
    if (!trimmed) return;
    setToken(trimmed);
    setError(null);
    setReady(true);
  };

  const refresh = async () => {
    setReady(false);
    setError(null);
    try {
      const r = await fetch("/handshake", { credentials: "omit" });
      if (!r.ok) {
        let detail = "";
        try {
          const body = await r.json();
          if (body?.detail) detail = `\n${body.detail}`;
        } catch { /* ignore */ }
        throw new Error(`handshake failed: ${r.status}${detail}`);
      }
      const data = await r.json();
      setToken(data.token);
    } catch (e) {
      setError(String(e));
    } finally {
      setReady(true);
    }
  };

  useEffect(() => { refresh(); }, []);
  return <Ctx.Provider value={{ token, ready, error, refresh, setManualToken }}>{children}</Ctx.Provider>;
}

export function useAuth() { return useContext(Ctx); }
