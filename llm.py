"""LLM client: OpenAI-compatible streaming chat completions with tool calls.

Works with Groq, OpenRouter, OpenAI, Together, vLLM, Basalt, anything that
speaks /v1/chat/completions. LLM_MODELS is a comma-separated fallback list:
if the first model is rate-limited or down before any text is produced, the
next one is tried (important on free tiers).
"""
import json
import os
import uuid

from openai import AsyncOpenAI


def _client():
    base = os.environ.get("LLM_BASE_URL", "https://api.groq.com/openai/v1")
    key = os.environ.get("LLM_API_KEY") or os.environ.get("GROQ_API_KEY") or os.environ.get("OPENROUTER_API_KEY") or "not-set"
    return AsyncOpenAI(base_url=base, api_key=key, timeout=float(os.environ.get("LLM_TIMEOUT", "30")), max_retries=0)


def models():
    raw = os.environ.get("LLM_MODELS") or os.environ.get("LLM_MODEL") or ""
    return [m.strip() for m in raw.split(",") if m.strip()]


async def stream_turn(messages, tools=None, temperature=None, max_tokens=None):
    """Async generator of events:
      {"type": "text", "text": "..."}       streamed content delta
      {"type": "tool_calls", "tool_calls": [{id,name,arguments}]}  end of a tool-call turn
      {"type": "done", "finish_reason": "..."}
    Falls back through models() if a provider errors before producing output.
    """
    client = _client()
    temp = temperature if temperature is not None else float(os.environ.get("LLM_TEMPERATURE", "0.45"))
    mtok = max_tokens if max_tokens is not None else int(os.environ.get("LLM_MAX_TOKENS", "320"))
    last_error = None

    for model in models():
        yielded = False
        calls = {}
        finish = None
        try:
            kwargs = {
                "model": model,
                "messages": messages,
                "temperature": temp,
                "max_tokens": mtok,
                "stream": True,
            }
            if tools:
                kwargs["tools"] = tools
                kwargs["tool_choice"] = "auto"
            stream = await client.chat.completions.create(**kwargs)
            async for chunk in stream:
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                delta = choice.delta
                if getattr(choice, "finish_reason", None):
                    finish = choice.finish_reason
                if delta is None:
                    continue
                text = getattr(delta, "content", None)
                if text:
                    yielded = True
                    yield {"type": "text", "text": text}
                for tc in (getattr(delta, "tool_calls", None) or []):
                    idx = tc.index if tc.index is not None else 0
                    slot = calls.setdefault(idx, {"id": None, "name": "", "arguments": ""})
                    if tc.id:
                        slot["id"] = tc.id
                    fn = tc.function
                    if fn is not None:
                        if fn.name:
                            slot["name"] += fn.name
                        if fn.arguments:
                            slot["arguments"] += fn.arguments
            if calls:
                out = []
                for idx in sorted(calls):
                    c = calls[idx]
                    out.append({
                        "id": c["id"] or f"call_{uuid.uuid4().hex[:12]}",
                        "type": "function",
                        "function": {"name": c["name"], "arguments": c["arguments"] or "{}"},
                    })
                yield {"type": "tool_calls", "tool_calls": out}
            yield {"type": "done", "finish_reason": finish or ("tool_calls" if calls else "stop")}
            return
        except Exception as e:  # provider error, rate limit, timeout
            last_error = f"{model}: {type(e).__name__}: {str(e)[:200]}"
            if yielded:
                # Already spoke part of the answer; don't restart on another model.
                yield {"type": "done", "finish_reason": "error"}
                return
            continue
    yield {"type": "error", "error": last_error or "no LLM models configured"}


async def complete(messages, max_tokens=200, temperature=0.2):
    """Non-streaming helper for post-call summaries. Returns text or ''."""
    client = _client()
    for model in models():
        try:
            r = await client.chat.completions.create(
                model=model, messages=messages, temperature=temperature, max_tokens=max_tokens
            )
            return (r.choices[0].message.content or "").strip()
        except Exception:
            continue
    return ""
