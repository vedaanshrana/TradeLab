"""Agent loop — streams the LLM turn, executes tool calls, yields SSE events.

Yields dicts of the form:
  {"type": "text", "delta": "..."}
  {"type": "tool_call", "id":..., "name":..., "args":..., "status":"running"|"done"}
  {"type": "tool_result", "id":..., "name":..., "result":..., "elapsed_ms":...}
  {"type": "error", "message": "..."}
  {"type": "done", "iterations": N}

The FastAPI SSE layer forwards these events to the frontend.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Iterator

from backend.agent.llm_client import LLMClient
from backend.agent.prompts import SYSTEM_PROMPT
from backend.agent.tools import all_tool_specs, call_tool, is_dangerous

log = logging.getLogger(__name__)


def run_agent_turn(client: LLMClient, ctx, session_id: str,
                   user_message: str, max_iterations: int = 24) -> Iterator[dict]:
    """Run one user turn to completion."""
    ctx.store.append_chat_message(session_id, "user", user_message)
    history = ctx.store.get_chat_history(session_id)
    messages: list[dict] = _build_messages(history)

    tool_specs = all_tool_specs()
    aggregate_text = ""
    total_iters = 0

    for it in range(max_iterations):
        total_iters = it + 1
        assistant_text = ""
        pending_tool_calls: list[dict] = []

        for ev in client.stream_chat(messages, tools=tool_specs):
            if ev.kind == "text":
                assistant_text += ev.text
                aggregate_text += ev.text
                yield {"type": "text", "delta": ev.text}
            elif ev.kind == "tool_call":
                pending_tool_calls.append(ev.tool_call)
                yield {"type": "tool_call", "id": ev.tool_call["id"],
                       "name": ev.tool_call["name"],
                       "args": _safe_parse(ev.tool_call["arguments"]),
                       "status": "queued"}
            elif ev.kind == "error":
                yield {"type": "error", "message": ev.error}
                ctx.store.append_chat_message(session_id, "assistant", assistant_text,
                                              {"error": ev.error})
                yield {"type": "done", "iterations": total_iters}
                return

        if not pending_tool_calls:
            ctx.store.append_chat_message(session_id, "assistant", assistant_text)
            yield {"type": "done", "iterations": total_iters}
            return

        # record assistant message with tool calls
        messages.append({
            "role": "assistant", "content": assistant_text,
            "tool_calls": pending_tool_calls,
        })
        ctx.store.append_chat_message(session_id, "assistant", assistant_text,
                                      {"tool_calls": pending_tool_calls})

        # execute tool calls (serial for simplicity; risky tools are already gated)
        for tc in pending_tool_calls:
            name = tc["name"]
            args = _safe_parse(tc["arguments"])
            yield {"type": "tool_call", "id": tc["id"], "name": name,
                   "args": args, "status": "running"}
            t0 = time.time()
            result = call_tool(name, args, ctx)
            elapsed = int((time.time() - t0) * 1000)
            # keep the LLM context small — cap serialized result at 8KB
            result_json = json.dumps(dict(result))
            if len(result_json) > 8000:
                result_json = result_json[:8000] + "…[truncated]"
            messages.append({"role": "tool", "tool_call_id": tc["id"],
                             "content": result_json})
            ctx.store.append_chat_message(session_id, "tool", result_json,
                                          {"tool_name": name, "id": tc["id"],
                                           "elapsed_ms": elapsed,
                                           "dangerous": is_dangerous(name)})
            yield {"type": "tool_result", "id": tc["id"], "name": name,
                   "result": dict(result), "elapsed_ms": elapsed}

    yield {"type": "error",
           "message": f"Iteration limit ({max_iterations}) reached without a final answer."}
    yield {"type": "done", "iterations": total_iters}


def _build_messages(history: list[dict]) -> list[dict]:
    """Reconstruct multi-turn messages for the LLM from the chat log.

    We keep the last 12 user/assistant/tool turns to bound context size.
    Tool messages need their original tool_call_id (stored in meta.id).
    """
    tail = history[-40:] if len(history) > 40 else history[:]
    msgs: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
    for h in tail:
        role = h["role"]
        meta = h.get("meta") or {}
        content = h["content"]
        if role == "user":
            msgs.append({"role": "user", "content": content})
        elif role == "assistant":
            entry = {"role": "assistant", "content": content}
            if meta.get("tool_calls"):
                entry["tool_calls"] = meta["tool_calls"]
            msgs.append(entry)
        elif role == "tool":
            tid = meta.get("id") or ""
            if tid:
                msgs.append({"role": "tool", "tool_call_id": tid, "content": content})
    return msgs


def _safe_parse(s):
    if isinstance(s, dict):
        return s
    try:
        return json.loads(s or "{}")
    except Exception:
        return {"_raw": s}
