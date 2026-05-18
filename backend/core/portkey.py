"""
core/portkey.py — Route OpenAI SDK traffic through Portkey's AI Gateway for
observability (prompts, completions, tool calls, tokens, latency, cost).

Design: zero behavioral change when PORTKEY_API_KEY is unset. When set, every
OpenAI client construction site asks this module for kwargs to merge in. The
SDK then talks to api.portkey.ai/v1, which forwards to OpenAI and records the
exchange in Portkey's dashboard. The user's existing OPENAI_API_KEY is still
the bearer token to OpenAI itself — Portkey just sits in front.

Stage 1: OpenAI only. Anthropic + Gemini still go direct. Once OpenAI is
verified end-to-end in the Portkey UI we'll repeat the pattern for them.

Public API:
    portkey_openai_kwargs(api_key)
        → dict to ** into OpenAI()/AsyncOpenAI() constructors.
          Adds base_url + default_headers. Returns {} when disabled.

    portkey_extra_headers()
        → dict to pass as `extra_headers=` on a per-call basis (trace_id,
          metadata). Returns {} when disabled. Use this when you can't
          rebuild the client and need to attach per-request context.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from core.portkey_context import build_metadata_header, get_trace_id

logger = logging.getLogger(__name__)


PORTKEY_GATEWAY_BASE_URL = "https://api.portkey.ai/v1"


def _portkey_api_key() -> str | None:
    """Return the Portkey API key, or None if observability is disabled."""
    key = (os.environ.get("PORTKEY_API_KEY") or "").strip()
    return key or None


def is_enabled_for_openai() -> bool:
    """OpenAI routing is on when PORTKEY_API_KEY is set and the per-provider
    kill switch hasn't been flipped off (default-on)."""
    if not _portkey_api_key():
        return False
    return os.environ.get("PORTKEY_ROUTE_OPENAI", "1") != "0"


def is_enabled_for_anthropic() -> bool:
    """Anthropic routing is on when PORTKEY_API_KEY is set and the per-provider
    kill switch hasn't been flipped off (default-on)."""
    if not _portkey_api_key():
        return False
    return os.environ.get("PORTKEY_ROUTE_ANTHROPIC", "1") != "0"


def _base_default_headers(provider: str = "openai") -> dict[str, str]:
    """Static headers that go on every request (no per-call context)."""
    pk = _portkey_api_key()
    if not pk:
        return {}
    headers = {
        "x-portkey-api-key": pk,
        # Forward the SDK's existing Authorization bearer to the named
        # provider. Portkey treats this as a pass-through.
        "x-portkey-provider": provider,
    }
    return headers


def portkey_anthropic_kwargs(api_key: str | None = None, *, is_async: bool = False) -> dict[str, Any]:
    """Kwargs to merge into an Anthropic()/AsyncAnthropic() constructor.

    Returns {} when Portkey is disabled — the Anthropic SDK then talks
    directly to api.anthropic.com. When enabled, the SDK talks to
    api.portkey.ai/v1 with x-portkey-provider: anthropic, and Portkey
    forwards to Anthropic while recording the exchange.

    Per-call context (trace_id, metadata) is layered on by extra_headers
    on each .messages.create() call — see portkey_extra_headers().
    """
    if not is_enabled_for_anthropic():
        return {}
    return {
        "base_url": PORTKEY_GATEWAY_BASE_URL,
        "default_headers": _base_default_headers("anthropic"),
        "http_client": _build_logging_async_http_client() if is_async else _build_logging_http_client(),
    }


def portkey_openai_kwargs(api_key: str | None = None, *, is_async: bool = False) -> dict[str, Any]:
    """Kwargs to merge into an OpenAI()/AsyncOpenAI() constructor.

    Set is_async=True for AsyncOpenAI so we install an httpx.AsyncClient
    (the SDK rejects a sync client passed to AsyncOpenAI and vice versa).
    Most call sites use sync OpenAI(), which is the default.

    When enabled, returns base_url + default_headers so the SDK talks to
    Portkey, plus an http_client that logs every call to noteweave_
    observability.llm_calls. When disabled, returns {} so the call site
    behaves identically to before.

    Per-request context (trace_id, metadata) is layered on by extra_headers
    on each .create() call, not here — default_headers only carries the
    static auth pair.
    """
    if not is_enabled_for_openai():
        return {}
    return {
        "base_url": PORTKEY_GATEWAY_BASE_URL,
        "default_headers": _base_default_headers("openai"),
        "http_client": _build_logging_async_http_client() if is_async else _build_logging_http_client(),
    }


# ── HTTP-level auto-logger ───────────────────────────────────────────────────

def _emit_log_from_response(req_headers, resp_headers, status_code: int, elapsed_s: float | None, error_body: str | None) -> None:
    """Shared body for both sync + async response hooks. Parses our request
    headers + response headers and enqueues one row to llm_calls.
    """
    try:
        trace_id = req_headers.get("x-portkey-trace-id")
        md_raw = req_headers.get("x-portkey-metadata") or "{}"
        try:
            md = json.loads(md_raw)
        except Exception:
            md = {}
        openai_request_id = resp_headers.get("x-request-id")

        from core.llm_call_log import log_llm_call
        log_llm_call(
            trace_id=trace_id,
            openai_request_id=openai_request_id,
            user_id=md.get("_user"),
            session_id=md.get("noteweave_session_id") or trace_id,
            agent_name=md.get("agent"),
            iteration=_to_int(md.get("iteration")),
            model=None,  # token/model usage isn't in headers; finalized
                         # elsewhere if/when we add a streaming wrapper
            status=status_code,
            finish_reason=None,
            duration_ms=int(elapsed_s * 1000) if elapsed_s else None,
            error_message=error_body,
        )
    except Exception:
        logger.exception("portkey http hook: failed to log call")


def _build_logging_http_client():
    """Sync httpx.Client with request + response hooks. Used by OpenAI()."""
    import time as _t
    import httpx

    def on_request(request: httpx.Request) -> None:
        # Stamp start time on the request so the response hook can compute
        # duration. response.elapsed is only readable AFTER the body has
        # been consumed, which is too late for streaming endpoints.
        try:
            request.extensions["nw_started_at"] = _t.monotonic()
        except Exception:
            pass

    def on_response(response: httpx.Response) -> None:
        # Hook MUST swallow all exceptions; httpx propagates anything raised
        # here as a connection error to the caller.
        try:
            if "portkey.ai" not in (response.request.url.host or ""):
                return
            started_at = response.request.extensions.get("nw_started_at")
            elapsed = (_t.monotonic() - started_at) if started_at else None
            err: str | None = None
            if response.status_code >= 400:
                try:
                    response.read()
                    err = response.text[:2000]
                except Exception:
                    err = f"HTTP {response.status_code}"
            _emit_log_from_response(
                response.request.headers, response.headers, response.status_code, elapsed, err,
            )
        except Exception:
            logger.exception("portkey http hook (sync): suppressed")

    return httpx.Client(event_hooks={"request": [on_request], "response": [on_response]})


def _build_logging_async_http_client():
    """Async httpx.AsyncClient with request + response hooks."""
    import time as _t
    import httpx

    async def on_request(request: httpx.Request) -> None:
        try:
            request.extensions["nw_started_at"] = _t.monotonic()
        except Exception:
            pass

    async def on_response(response: httpx.Response) -> None:
        try:
            if "portkey.ai" not in (response.request.url.host or ""):
                return
            started_at = response.request.extensions.get("nw_started_at")
            elapsed = (_t.monotonic() - started_at) if started_at else None
            err: str | None = None
            if response.status_code >= 400:
                try:
                    await response.aread()
                    err = response.text[:2000]
                except Exception:
                    err = f"HTTP {response.status_code}"
            _emit_log_from_response(
                response.request.headers, response.headers, response.status_code, elapsed, err,
            )
        except Exception:
            logger.exception("portkey http hook (async): suppressed")

    return httpx.AsyncClient(event_hooks={"request": [on_request], "response": [on_response]})


def _to_int(v: Any) -> int | None:
    if v is None:
        return None
    try:
        return int(str(v))
    except Exception:
        return None


def portkey_extra_headers(provider: str = "openai") -> dict[str, str]:
    """Per-request headers carrying the current trace_id + metadata.

    Pass as `extra_headers=` on the LLM call:
        client.chat.completions.create(..., extra_headers=portkey_extra_headers())          # OpenAI
        client.messages.create(..., extra_headers=portkey_extra_headers("anthropic"))      # Anthropic

    Safe to call unconditionally — returns {} when Portkey is disabled or
    when no trace_id has been bound in the current task.
    """
    if provider == "anthropic":
        if not is_enabled_for_anthropic():
            return {}
    else:
        if not is_enabled_for_openai():
            return {}
    headers: dict[str, str] = {}
    trace_id = get_trace_id()
    if trace_id:
        headers["x-portkey-trace-id"] = trace_id
    md = build_metadata_header()
    if md:
        try:
            headers["x-portkey-metadata"] = json.dumps(md, default=str)
        except Exception:
            logger.exception("portkey: failed to serialize metadata header")
    # Per-user training/log opt-out: when on, Portkey routes the call
    # (we still get cost + latency metrics) but does not persist prompt
    # or completion bodies. Docs: portkey.ai/docs/product/observability/logs
    try:
        from core.portkey_context import get_opt_out_training
        if get_opt_out_training():
            headers["x-portkey-debug"] = "false"
    except Exception:
        pass
    return headers
