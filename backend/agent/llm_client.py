"""LLM provider abstraction.

Supports:
  - anthropic (Claude API, native tool use)
  - openai / openrouter / deepseek / groq / gemini (openai-compatible)
  - ollama (local, openai-compatible)

Streams token deltas + tool calls uniformly. Only your configured API key is
sent to your configured provider — no third-party gateway is hardcoded (unlike
the original repo's default OpenRouter setup).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Iterator, Optional

log = logging.getLogger(__name__)


class _SlidingWindowRateLimiter:
    """Thread-safe 60-second sliding-window RPM & TPM limiter."""

    def __init__(self, rpm_limit: int = 30, tpm_limit: int = 8000):
        self.rpm_limit = max(0, rpm_limit)
        self.tpm_limit = max(0, tpm_limit)
        self._lock = threading.Lock()
        self._req_times: deque[float] = deque()
        self._token_entries: deque[tuple[float, int]] = deque()

    def _prune(self, now: float) -> None:
        cutoff = now - 60.0
        while self._req_times and self._req_times[0] < cutoff:
            self._req_times.popleft()
        while self._token_entries and self._token_entries[0][0] < cutoff:
            self._token_entries.popleft()

    def acquire(self, estimated_tokens: int) -> None:
        if self.rpm_limit <= 0 and self.tpm_limit <= 0:
            return
        while True:
            wait_sec = 0.0
            with self._lock:
                now = time.monotonic()
                self._prune(now)
                if self.rpm_limit > 0 and len(self._req_times) >= self.rpm_limit:
                    wait_sec = max(wait_sec, (self._req_times[0] + 60.05) - now)
                if self.tpm_limit > 0 and self._token_entries:
                    used_tokens = sum(t for _, t in self._token_entries)
                    if used_tokens + estimated_tokens > self.tpm_limit:
                        wait_sec = max(wait_sec, (self._token_entries[0][0] + 60.05) - now)
                if wait_sec <= 0:
                    self._req_times.append(now)
                    if self.tpm_limit > 0:
                        self._token_entries.append((now, max(1, estimated_tokens)))
                    return
            log.info("Rate limiter throttling for %.2fs", wait_sec)
            time.sleep(min(wait_sec, 15.0))


def _estimate_tokens(messages: list[dict], tools: Optional[list[dict]]) -> int:
    chars = sum(len(json.dumps(m, default=str)) for m in messages)
    if tools:
        chars += len(json.dumps(tools, default=str))
    return max(100, chars // 4)


def _format_llm_error(err: Exception, provider: str, model: str) -> str:
    """Convert raw provider exceptions into clean, actionable messages."""
    status = getattr(err, "status_code", None)
    msg = str(err)
    lower = msg.lower()
    if status == 401 or "invalid_api_key" in lower or "authentication" in lower or "unauthorized" in lower:
        return f"Authentication failed for {provider}: please check your API key in Settings."
    if status == 429 or "rate_limit" in lower or "rate limit" in lower or "too many requests" in lower:
        return (f"Rate limit reached for {provider} ({model}). "
                "Please wait a few seconds and retry, or adjust RPM/TPM limits.")
    if status == 404 or "model_not_found" in lower or "does not exist" in lower:
        return f"Model '{model}' was not found on {provider}. Check the model ID in Settings."
    if status == 400 and ("context" in lower or "token" in lower or "too large" in lower):
        return f"Request exceeded {model}'s context/token limit. Try starting a new chat session."
    if "timeout" in lower or "timed out" in lower:
        return f"Request to {provider} timed out. Please retry."
    if "connection" in lower or "connect" in lower:
        return f"Could not reach {provider} API. Check your internet connection or Base URL."
    return f"LLM error ({provider}/{model}): {msg}"


@dataclass
class ToolCallDelta:
    id: str
    name: str
    arguments_json: str    # accumulated so far


@dataclass
class StreamEvent:
    kind: str              # "text" | "tool_call" | "tool_call_delta" | "end" | "error"
    text: str = ""
    tool_call: Optional[dict] = None    # {"id","name","arguments"}
    error: str = ""


class LLMClient:
    def __init__(self, provider: str, model: str, api_key: str,
                 base_url: str = "", temperature: float = 0.2,
                 max_tokens: int = 2048, timeout: int = 180,
                 rpm_limit: int = 30, tpm_limit: int = 8000,
                 max_retries: int = 3, retry_base_seconds: float = 2.0):
        self.provider = provider.lower().strip()
        self.model = model
        self.api_key = api_key
        self.base_url = base_url
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.max_retries = max(0, max_retries)
        self.retry_base_seconds = max(0.5, retry_base_seconds)
        self._limiter = _SlidingWindowRateLimiter(rpm_limit=rpm_limit, tpm_limit=tpm_limit)

    # ------------------------------------------------------------------
    def stream_chat(self, messages: list[dict], tools: Optional[list[dict]] = None
                    ) -> Iterator[StreamEvent]:
        """Uniform streaming interface. `messages` is a list of dicts with:
          - {"role":"system"/"user"/"assistant","content":"..."}
          - {"role":"assistant","tool_calls":[...]}
          - {"role":"tool","tool_call_id":"...","content":"..."}
        `tools` is a list of OpenAI-format tool specs.
        Yields StreamEvent objects until "end".
        """
        est_tokens = _estimate_tokens(messages, tools)
        last_err: Optional[Exception] = None

        for attempt in range(self.max_retries + 1):
            emitted_any = False
            try:
                self._limiter.acquire(est_tokens)
                gen = (self._stream_anthropic(messages, tools)
                       if self.provider == "anthropic"
                       else self._stream_openai_compat(messages, tools))
                for ev in gen:
                    if ev.kind in ("text", "tool_call"):
                        emitted_any = True
                    yield ev
                return
            except Exception as e:
                last_err = e
                status = getattr(e, "status_code", None)
                lower = str(e).lower()
                is_rate_or_transient = (
                    status in (429, 500, 502, 503, 504)
                    or "rate_limit" in lower
                    or "rate limit" in lower
                    or "too many requests" in lower
                    or "timeout" in lower
                )
                if not emitted_any and is_rate_or_transient and attempt < self.max_retries:
                    retry_after = self._extract_retry_after(e)
                    delay = retry_after if retry_after is not None else self.retry_base_seconds * (2 ** attempt)
                    delay = min(delay, 30.0)
                    log.warning("LLM transient/rate-limit error (%s/%s), retrying in %.1fs (attempt %d/%d)",
                                self.provider, self.model, delay, attempt + 1, self.max_retries)
                    time.sleep(delay)
                    continue
                log.exception("LLM stream failed")
                yield StreamEvent(kind="error", error=_format_llm_error(e, self.provider, self.model))
                yield StreamEvent(kind="end")
                return

        if last_err is not None:
            yield StreamEvent(kind="error", error=_format_llm_error(last_err, self.provider, self.model))
            yield StreamEvent(kind="end")

    @staticmethod
    def _extract_retry_after(err: Exception) -> Optional[float]:
        resp = getattr(err, "response", None)
        headers = getattr(resp, "headers", None)
        if headers:
            ra = headers.get("retry-after") or headers.get("Retry-After")
            if ra:
                try:
                    return float(ra)
                except ValueError:
                    pass
        return None

    # ------------------------------------------------------------ Anthropic
    def _stream_anthropic(self, messages, tools):
        try:
            import anthropic
        except ImportError as e:
            raise RuntimeError("Install `anthropic` for the Claude provider "
                               "(pip install anthropic).") from e
        client = anthropic.Anthropic(api_key=self.api_key,
                                     base_url=self.base_url or None,
                                     timeout=self.timeout)

        system_content = ""
        conv: list[dict] = []
        for m in messages:
            if m["role"] == "system":
                system_content = (system_content + "\n\n" + m["content"]).strip()
                continue
            if m["role"] == "tool":
                conv.append({"role": "user", "content": [{
                    "type": "tool_result",
                    "tool_use_id": m["tool_call_id"],
                    "content": m["content"],
                }]})
                continue
            if m["role"] == "assistant" and m.get("tool_calls"):
                blocks = []
                if m.get("content"):
                    blocks.append({"type": "text", "text": m["content"]})
                for tc in m["tool_calls"]:
                    blocks.append({
                        "type": "tool_use", "id": tc["id"], "name": tc["name"],
                        "input": json.loads(tc["arguments"]) if isinstance(tc["arguments"], str) else tc["arguments"],
                    })
                conv.append({"role": "assistant", "content": blocks})
                continue
            conv.append({"role": m["role"], "content": m["content"]})

        anthropic_tools = None
        if tools:
            anthropic_tools = [{
                "name": t["function"]["name"],
                "description": t["function"]["description"],
                "input_schema": t["function"]["parameters"],
            } for t in tools]

        with client.messages.stream(
            model=self.model, max_tokens=self.max_tokens,
            temperature=self.temperature, system=system_content or "You are a helpful assistant.",
            messages=conv, tools=anthropic_tools,
        ) as stream:
            current_tool_id: Optional[str] = None
            current_tool_name: Optional[str] = None
            current_tool_args = ""
            for event in stream:
                t = getattr(event, "type", "")
                if t == "content_block_start":
                    block = event.content_block
                    if getattr(block, "type", "") == "tool_use":
                        current_tool_id = block.id
                        current_tool_name = block.name
                        current_tool_args = ""
                elif t == "content_block_delta":
                    d = event.delta
                    if getattr(d, "type", "") == "text_delta":
                        yield StreamEvent(kind="text", text=d.text)
                    elif getattr(d, "type", "") == "input_json_delta":
                        current_tool_args += d.partial_json
                elif t == "content_block_stop":
                    if current_tool_id:
                        yield StreamEvent(kind="tool_call", tool_call={
                            "id": current_tool_id, "name": current_tool_name,
                            "arguments": current_tool_args or "{}",
                        })
                        current_tool_id = current_tool_name = None
                        current_tool_args = ""
        yield StreamEvent(kind="end")

    # ---------------------------------------------------- OpenAI-compatible
    def _stream_openai_compat(self, messages, tools):
        try:
            from openai import OpenAI
        except ImportError as e:
            raise RuntimeError("Install `openai` (pip install openai)") from e

        base = self.base_url or self._default_base_url()
        client = OpenAI(api_key=self.api_key or "not-needed", base_url=base or None,
                        timeout=self.timeout)

        oa_messages: list[dict] = []
        for m in messages:
            if m["role"] == "tool":
                oa_messages.append({"role": "tool", "tool_call_id": m["tool_call_id"],
                                    "content": m["content"]})
            elif m["role"] == "assistant" and m.get("tool_calls"):
                oa_messages.append({
                    "role": "assistant", "content": m.get("content", ""),
                    "tool_calls": [{"id": tc["id"], "type": "function",
                                     "function": {"name": tc["name"],
                                                  "arguments": tc["arguments"] if isinstance(tc["arguments"], str)
                                                              else json.dumps(tc["arguments"])}}
                                    for tc in m["tool_calls"]],
                })
            else:
                oa_messages.append({"role": m["role"], "content": m["content"]})

        kwargs = dict(model=self.model, messages=oa_messages,
                      temperature=self.temperature, max_tokens=self.max_tokens,
                      stream=True)
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        stream = client.chat.completions.create(**kwargs)
        tool_calls_buffer: dict[int, dict] = {}
        for chunk in stream:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                yield StreamEvent(kind="text", text=delta.content)
            if getattr(delta, "tool_calls", None):
                for tc in delta.tool_calls:
                    idx = tc.index
                    buf = tool_calls_buffer.setdefault(
                        idx, {"id": "", "name": "", "arguments": ""})
                    if tc.id:
                        buf["id"] = tc.id
                    if tc.function:
                        if tc.function.name:
                            buf["name"] = tc.function.name
                        if tc.function.arguments:
                            buf["arguments"] += tc.function.arguments
            if chunk.choices[0].finish_reason:
                for buf in tool_calls_buffer.values():
                    if buf["id"] and buf["name"]:
                        yield StreamEvent(kind="tool_call", tool_call=buf)
                tool_calls_buffer.clear()
                break
        yield StreamEvent(kind="end")

    def _default_base_url(self) -> str:
        return {
            "openai": "https://api.openai.com/v1",
            "openrouter": "https://openrouter.ai/api/v1",
            "deepseek": "https://api.deepseek.com/v1",
            "groq": "https://api.groq.com/openai/v1",
            "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
            "ollama": "http://localhost:11434/v1",
        }.get(self.provider, "")
