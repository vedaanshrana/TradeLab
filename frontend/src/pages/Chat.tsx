import { useEffect, useRef, useState } from "react";
import { api, openChatStream } from "../lib/api";
import { useToast } from "../lib/toast";

type Msg = { role: "user" | "assistant" | "tool"; content: string; meta?: any };
type ToolStep = {
  id: string;
  name: string;
  state: "queued" | "running" | "done";
  args?: any;
  result?: any;
  elapsed_ms?: number;
};

export function Chat() {
  const [sessions, setSessions] = useState<any[]>([]);
  const [sid, setSid] = useState<string | null>(null);
  const [messages, setMessages] = useState<Msg[]>([]);
  const [draft, setDraft] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [assistantText, setAssistantText] = useState("");
  const [toolEvents, setToolEvents] = useState<ToolStep[]>([]);
  const scrollRef = useRef<HTMLDivElement>(null);
  const toast = useToast();

  const refreshSessions = async () => {
    const s = await api.chat.sessions();
    setSessions(s);
    if (!sid && s.length > 0) selectSession(s[0].id);
  };
  useEffect(() => { refreshSessions(); }, []);

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: 1e9, behavior: "smooth" });
  }, [messages, assistantText, toolEvents]);

  const selectSession = async (id: string) => {
    setSid(id);
    const h = await api.chat.history(id);
    setMessages(h.messages.filter((m: any) => m.role !== "system"));
    setAssistantText("");
    setToolEvents([]);
  };

  const newSession = async () => {
    const r = await api.chat.newSession("New chat");
    await refreshSessions();
    selectSession(r.session_id);
  };

  const deleteSession = async (id: string) => {
    if (!confirm("Delete this chat?")) return;
    await api.chat.del(id);
    if (sid === id) { setSid(null); setMessages([]); }
    refreshSessions();
  };

  const send = async () => {
    if (!draft.trim() || streaming) return;
    let currentSid = sid;
    if (!currentSid) {
      const r = await api.chat.newSession("New chat");
      currentSid = r.session_id;
      setSid(currentSid);
      refreshSessions();
    }
    const userMsg = draft.trim();
    setMessages((prev) => [...prev, { role: "user", content: userMsg }]);
    setDraft("");
    setStreaming(true);
    setAssistantText("");
    setToolEvents([]);

    try {
      await openChatStream(
        currentSid, userMsg,
        (kind, ev) => {
          if (kind === "text") setAssistantText((t) => t + ev.delta);
          else if (kind === "tool_call") {
            setToolEvents((te) => {
              const id = ev.id || `${ev.name}-${te.length}`;
              const idx = te.findIndex((t) => t.id === id);
              const nextState = (ev.status === "running" ? "running" : "queued") as ToolStep["state"];
              if (idx >= 0) {
                const copy = [...te];
                copy[idx] = { ...copy[idx], state: nextState, args: ev.args ?? copy[idx].args };
                return copy;
              }
              return [...te, { id, name: ev.name, state: nextState, args: ev.args }];
            });
          } else if (kind === "tool_result") {
            setToolEvents((te) => {
              const idx = ev.id
                ? te.findIndex((t) => t.id === ev.id)
                : te.findIndex((t) => t.name === ev.name && t.state !== "done");
              if (idx >= 0) {
                const copy = [...te];
                copy[idx] = { ...copy[idx], state: "done", result: ev.result, elapsed_ms: ev.elapsed_ms };
                return copy;
              }
              return [...te, { id: ev.id || `${ev.name}-${te.length}`, name: ev.name,
                             state: "done", result: ev.result, elapsed_ms: ev.elapsed_ms }];
            });
          } else if (kind === "error") {
            toast("err", ev.message || "Agent error");
          }
        },
        async () => {
          setStreaming(false);
          if (currentSid) {
            const h = await api.chat.history(currentSid);
            setMessages(h.messages.filter((m: any) => m.role !== "system"));
            setAssistantText("");
            setToolEvents([]);
          }
        }
      );
    } catch (e) {
      toast("err", String(e));
      setStreaming(false);
    }
  };

  return (
    <div>
      <div className="topbar">
        <h1>Chat with TradeLab</h1>
        <button className="primary" onClick={newSession}>+ New chat</button>
      </div>
      <div className="chat-shell">
        <aside className="chat-sidebar">
          <div className="text-dim text-sm mb-2">Sessions</div>
          {sessions.length === 0 && <div className="text-dim text-sm">No chats yet.</div>}
          {sessions.map((s) => (
            <div key={s.id}
              className={`chat-session ${s.id === sid ? "active" : ""}`}
              onClick={() => selectSession(s.id)}>
              <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{s.title}</span>
              <span className="ghost" onClick={(e) => { e.stopPropagation(); deleteSession(s.id); }}
                style={{ color: "var(--muted)", cursor: "pointer" }}>✕</span>
            </div>
          ))}
        </aside>
        <div className="chat-panel">
          <div className="chat-messages" ref={scrollRef}>
            {messages.length === 0 && !assistantText && (
              <div className="text-dim" style={{ padding: 24, textAlign: "center" }}>
                Ask TradeLab anything: "What is RSI on RELIANCE right now?"
                · "Backtest an SMA crossover on the Nifty 50 top 10."
                · "Show my portfolio's day P&amp;L."
              </div>
            )}
            {messages.map((m, i) => renderMessage(m, i))}
            {toolEvents.length > 0 && (
              <div className="tool-timeline">
                {toolEvents.map((t) => {
                  const isDone = t.state === "done";
                  const isErr = isDone && t.result?.ok === false;
                  const dotClass = isDone ? (isErr ? "error" : "done") : "running";
                  return (
                    <div className="tool-step" key={t.id}>
                      <div className={`tool-dot ${dotClass}`} aria-label={t.state}>
                        {isDone ? (isErr ? "✕" : "✓") : ""}
                      </div>
                      <div className="tool-step-card">
                        <div className="tool-step-head">
                          <span><code>{t.name}</code></span>
                          <span>
                            {!isDone
                              ? "running…"
                              : t.elapsed_ms != null
                                ? `${t.elapsed_ms} ms`
                                : "done"}
                          </span>
                        </div>
                        {t.result?.ok === false && (
                          <div style={{ color: "var(--red)", marginTop: 4 }}>error: {t.result.error}</div>
                        )}
                        {t.result?.ok && (
                          <details style={{ marginTop: 4 }}>
                            <summary style={{ cursor: "pointer" }}>result</summary>
                            <pre style={{ fontSize: 11, maxHeight: 260, overflow: "auto", marginTop: 6 }}>
                              {JSON.stringify(t.result, null, 2).slice(0, 3000)}
                            </pre>
                          </details>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
            {assistantText && (
              <div className="chat-bubble assistant">
                {assistantText}
                {streaming && <span style={{ opacity: 0.5 }}>▍</span>}
              </div>
            )}
          </div>
          {streaming && (
            <div className="chat-running-notice" role="status">
              <span className="chat-running-pulse" />
              <span>
                {toolEvents.some((t) => t.state !== "done")
                  ? "Tools are running — please wait for the current task to finish before sending a new message."
                  : "TradeLab is generating a response — please wait before sending a new message."}
              </span>
            </div>
          )}
          <div className="chat-input">
            <textarea
              value={draft}
              disabled={streaming}
              onChange={(e) => setDraft(e.target.value)}
              placeholder={
                streaming
                  ? "Waiting for current response to finish…"
                  : "Message TradeLab…  (Shift+Enter for newline, Enter to send)"
              }
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
              }}
            />
            <button className="primary" onClick={send} disabled={streaming || !draft.trim()}>
              {streaming ? "Running…" : "Send"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

function renderMessage(m: Msg, i: number) {
  if (m.role === "user") return <div className="chat-bubble user" key={i}>{m.content}</div>;
  if (m.role === "assistant") return <div className="chat-bubble assistant" key={i}>{m.content || <i style={{opacity:0.6}}>[no text]</i>}</div>;
  if (m.role === "tool") {
    let parsed: any = null;
    try { parsed = JSON.parse(m.content); } catch {}
    return (
      <div className="chat-tool" key={i}>
        <b>tool</b> <code>{m.meta?.tool_name || "?"}</code>
        {parsed?.ok === false ? <div style={{ color: "var(--red)" }}>{parsed.error}</div> : null}
      </div>
    );
  }
  return null;
}
