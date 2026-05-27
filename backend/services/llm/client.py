"""
services/llm/client.py — The unified LLM client.

This is the single entry point for all LLM calls in noteweave. It replaces
the historical sprawl across utils/llm_utils.py, services/llm/llm_provider.py,
services/search/llm_client.py, and the ideation backends.

## Design

One `LLM` class. Async-first; sync wrappers for batch jobs.

The constructor takes a model id (e.g. "gpt-5.4", "claude-haiku-4-5"). The
provider is inferred from the prefix — `claude-*` → Anthropic, anything else
→ OpenAI. Every call automatically:
  - Resolves the API key via BYOK ContextVar (falls back to env)
  - Routes through Portkey when PORTKEY_API_KEY is set (gateway + dashboard)
  - Attaches per-call `x-portkey-trace-id` + `x-portkey-metadata` headers
  - Records usage to the per-session JSONL trail (services/llm/storage.py)
  - Raises `BYOKMissingKeyError` / `BYOKInvalidKeyError` for clean UI flows
  - Respects `supports_custom_temperature()` quirks (gpt-5 family)

## Public API

  llm = LLM("gpt-5.4")              # OpenAI
  llm = LLM("claude-sonnet-4-6")    # Anthropic

  # 1. Non-streaming completion
  text = await llm.complete(system="...", user="...", json_mode=True)

  # 2. Streaming text
  text = await llm.stream(system="...", user="...", on_chunk=async_callback)

  # 3. Full ReACT primitive (text + tool calls)
  result = await llm.stream_with_tools(
      system="...", messages=[...], tools=[...], tool_choice="auto",
      on_text_chunk=async_cb,
  )
  # result.text, result.tool_uses, result.stop_reason, result.usage

  # 4. Pydantic-validated structured output
  obj = await llm.structured(system="...", user="...", response_model=MySchema)

  # Sync wrappers — for batch jobs that aren't yet async
  text = llm.complete_sync(...)
  text = llm.stream_sync(...)

  # Pick model from session overrides for the current agent
  llm = LLM.for_agent("scoping", default="gpt-5.4")
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Type, TypeVar

from pydantic import BaseModel

from utils.llm_utils import (
    BYOKInvalidKeyError,
    BYOKMissingKeyError,
    _async_anthropic_client,
    _anthropic_client,
    _async_openai_client,
    _openai_client,
    _resolve_key,
    require_key,
    supports_custom_temperature,
)

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


# ── Public dataclasses ──────────────────────────────────────────────────────


@dataclass
class ToolStreamResult:
    """Returned by `LLM.stream_with_tools()` — captures everything the agent
    loop needs to drive its next iteration (text shown to user, tool_uses to
    execute, why the model stopped, and provider usage for billing).
    """
    text: str = ""
    tool_uses: list[dict] = field(default_factory=list)
    stop_reason: str = ""
    # provider-shaped raw usage dict — caller picks fields it cares about
    usage: dict = field(default_factory=dict)
    elapsed_ms: int = 0
    cancelled: bool = False  # True if cancel_check fired mid-stream


# ── The LLM class ───────────────────────────────────────────────────────────


class LLM:
    """Single LLM client for the noteweave backend.

    Construct with a model id. Provider is inferred from prefix.

    Per-call parameters (temperature, max_tokens, timeout) can be set on the
    instance or overridden per-call via kwargs.
    """

    def __init__(
        self,
        model: str,
        *,
        temperature: float = 0.7,
        max_tokens: int | None = None,
        timeout: float = 1200.0,
        max_retries: int = 5,
    ):
        if not model:
            raise ValueError("LLM requires a non-empty model id")
        self.model = model
        self.provider = "anthropic" if model.lower().startswith("claude") else "openai"
        self.temperature = temperature
        # OpenAI gpt-5 family uses `max_completion_tokens` not `max_tokens`,
        # and most OpenAI callers don't need a cap at all — the model picks.
        # Anthropic REQUIRES max_tokens, so we default it there when None.
        # Calls that genuinely need a cap pass max_tokens explicitly.
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.max_retries = max_retries

    # ── Construction helpers ──────────────────────────────────────────────

    @classmethod
    def for_agent(
        cls,
        agent_name: str,
        *,
        overrides: dict | None = None,
        default: str = "gpt-5.4",
        **kwargs,
    ) -> "LLM":
        """Pick the model from a session-level `model_overrides` dict for the
        given agent, else fall back to `default`.

        Caller supplies the overrides dict from session state — this helper
        does not reach into the session store directly (would create import
        cycles and tie LLM to the agent-runtime). The override map is the
        same {agent_name: model_id} dict the extension sends over WS.
        """
        ov = (overrides or {}).get(agent_name)
        model = (ov or "").strip() or default
        return cls(model, **kwargs)

    # ── 1. Non-streaming completion ───────────────────────────────────────

    def _resolve_max_tokens(self, override: int | None) -> int | None:
        """Resolve max_tokens for this call.

        For Anthropic the API requires a value, so default to 4096 when both
        the call-site and the instance leave it unset. For OpenAI we let it
        flow through as None so the SDK omits the param (default behavior).
        """
        if override is not None:
            return override
        if self.max_tokens is not None:
            return self.max_tokens
        return 4096 if self.provider == "anthropic" else None

    async def complete(
        self,
        *,
        system: str = "",
        user: str = "",
        history: list[dict] | None = None,
        json_mode: bool = False,
        reasoning_effort: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
        label: str = "complete",
        extra_metadata: dict | None = None,
    ) -> str:
        """One-shot non-streaming completion.

        Args:
            json_mode: When True, sets `response_format=json_object` on OpenAI
                and adds a strict-JSON system instruction on Claude. Returns
                JSON string; caller does json.loads. Claude's response is
                fence-stripped automatically.
            reasoning_effort: Passed through for gpt-5 family only.
            history: Prepended between system and user as `[{role, content}, ...]`.
            extra_metadata: Additional Portkey trace metadata for this call.
        """
        temp = self.temperature if temperature is None else temperature
        mt = self._resolve_max_tokens(max_tokens)
        to = self.timeout if timeout is None else timeout

        if self.provider == "anthropic":
            return await self._anthropic_complete(
                system=system, user=user, history=history,
                json_mode=json_mode, temperature=temp, max_tokens=mt,
                timeout=to, label=label, extra_metadata=extra_metadata,
            )
        return await self._openai_complete(
            system=system, user=user, history=history,
            json_mode=json_mode, reasoning_effort=reasoning_effort,
            temperature=temp, max_tokens=mt, timeout=to, label=label,
            extra_metadata=extra_metadata,
        )

    def complete_sync(self, **kwargs) -> str:
        """Synchronous wrapper for batch jobs not yet on async.

        Spins a fresh event loop — DO NOT call from inside a running
        asyncio loop.

        Context propagation note: when this is called from inside an
        executor thread via `loop.run_in_executor(None, lambda: ctx.run(fn))`
        the caller already sets the ContextVar state for this thread, so
        the asyncio.run we make here inherits it. No need to wrap in
        another copy_context() — doing so previously caused the
        underlying asyncio.run to close shared event-loop handles
        (asyncpg pool, etc.) and bubbled as 'Event loop is closed' on
        subsequent calls in the same worker.
        """
        return asyncio.run(self.complete(**kwargs))

    # ── 2. Streaming text ─────────────────────────────────────────────────

    async def stream(
        self,
        *,
        system: str = "",
        user: str = "",
        on_chunk: Callable[[str], Awaitable[None] | None],
        history: list[dict] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        label: str = "stream",
        extra_metadata: dict | None = None,
    ) -> str:
        """Stream text deltas to `on_chunk` (sync or async callable), return
        the final assembled text.

        No retries — re-emitting already-delivered chunks on retry would
        confuse the UI. Caller falls back to `complete()` on error if it
        wants retry semantics.
        """
        temp = self.temperature if temperature is None else temperature
        mt = self._resolve_max_tokens(max_tokens)

        if self.provider == "anthropic":
            return await self._anthropic_stream(
                system=system, user=user, on_chunk=on_chunk, history=history,
                temperature=temp, max_tokens=mt, label=label,
                extra_metadata=extra_metadata,
            )
        return await self._openai_stream(
            system=system, user=user, on_chunk=on_chunk, history=history,
            temperature=temp, max_tokens=mt, label=label,
            extra_metadata=extra_metadata,
        )

    def stream_sync(self, **kwargs) -> str:
        return asyncio.run(self.stream(**kwargs))

    # ── Continuation completion (for long-output batch jobs) ──────────────

    async def complete_with_continuation(
        self,
        *,
        system: str,
        user: str,
        sentinel: str = "[[END]]",
        max_continuations: int = 5,
        on_chunk: Callable[[str], Awaitable[None] | None] | None = None,
        label: str = "continuation",
    ) -> str:
        """Generate a long response that may exceed max_tokens per call.

        Asks the model to end with `sentinel` when finished. If the response
        comes back without it, re-prompts with the partial text and asks
        the model to resume. Used by the critic and recommender for outputs
        that routinely hit length caps.

        Streams via on_chunk if provided; sentinel is filtered from the
        streamed deltas and the returned text. Caps at `max_continuations`
        to prevent runaway billing.
        """
        instr = (
            f"\n\nIMPORTANT: When completely finished, end your output with the "
            f"literal token {sentinel} on its own line. Do not emit {sentinel} "
            f"before the response is fully complete."
        )
        first_user = user + instr

        accumulated = ""
        for part in range(max_continuations + 1):
            part_label = f"{label}.part{part}" if part > 0 else label
            if part == 0:
                prompt_user = first_user
            else:
                prompt_user = (
                    f"{first_user}\n\n"
                    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    "PARTIAL RESPONSE SO FAR (you were cut off due to length limits):\n"
                    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"{accumulated}\n"
                    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    "Resume writing exactly from where the partial response above ends. "
                    "Do not repeat any content already written. Do not restart sections. "
                    "Continue mid-sentence if you stopped mid-sentence. "
                    f"End with {sentinel} on its own line when fully done."
                )

            # Buffer-and-filter so sentinel never reaches on_chunk.
            if on_chunk is not None:
                buf = {"text": "", "emitted": 0, "sentinel_seen": False}

                async def _filtered_on_chunk(delta: str, _buf=buf, _cb=on_chunk):
                    if _buf["sentinel_seen"]:
                        return
                    _buf["text"] += delta
                    safe = max(0, len(_buf["text"]) - len(sentinel))
                    if safe > _buf["emitted"]:
                        emit_slice = _buf["text"][_buf["emitted"]:safe]
                        _buf["emitted"] = safe
                        if emit_slice:
                            result = _cb(emit_slice)
                            if asyncio.iscoroutine(result):
                                await result

                chunk_text = await self.stream(
                    system=system, user=prompt_user,
                    on_chunk=_filtered_on_chunk, label=part_label,
                )
            else:
                chunk_text = await self.complete(
                    system=system, user=prompt_user, label=part_label,
                )

            stripped = chunk_text.rstrip()
            if stripped.endswith(sentinel):
                accumulated += stripped[: -len(sentinel)].rstrip()
                return accumulated
            accumulated += chunk_text

        # max_continuations exhausted — return whatever we have.
        return accumulated

    def complete_with_continuation_sync(self, **kwargs) -> str:
        return asyncio.run(self.complete_with_continuation(**kwargs))

    # ── 3. Tool-loop streaming (the ReACT primitive) ─────────────────────

    async def stream_with_tools(
        self,
        *,
        system: str,
        messages: list[dict],
        tools: list[dict],
        tool_choice: str | dict = "auto",
        on_text_chunk: Callable[[str], Awaitable[None] | None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        label: str = "tools",
        retries: int = 5,
        retry_backoff_base: float = 2.0,
    ) -> ToolStreamResult:
        """The primitive every ReACT agent loop is built on.

        Streams text + captures tool_uses + reports stop_reason in a
        provider-agnostic shape. `messages` is the full conversation; the
        helper does NOT prepend system into the messages list — OpenAI takes
        system as a `role=system` first message, Anthropic as a top-level
        `system` kwarg, and the implementations below handle that.

        Args:
            cancel_check: Sync callable polled between stream chunks. When it
                returns True, the stream is closed early and the partial
                result is returned with `cancelled=True`. Used by the agent
                loop to honor user-initiated Stop without waiting for the
                LLM to finish.
            retries: Number of times to retry the initial connect on
                transient failures. Retries do NOT re-deliver chunks the
                user already saw — they only cover the connect+first-chunk
                window. Set to 1 to disable.
        """
        temp = self.temperature if temperature is None else temperature
        mt = self._resolve_max_tokens(max_tokens)

        if self.provider == "anthropic":
            return await self._anthropic_stream_with_tools(
                system=system, messages=messages, tools=tools,
                tool_choice=tool_choice, on_text_chunk=on_text_chunk,
                cancel_check=cancel_check,
                temperature=temp, max_tokens=mt, label=label,
                retries=retries, retry_backoff_base=retry_backoff_base,
            )
        return await self._openai_stream_with_tools(
            system=system, messages=messages, tools=tools,
            tool_choice=tool_choice, on_text_chunk=on_text_chunk,
            cancel_check=cancel_check,
            temperature=temp, max_tokens=mt,
            reasoning_effort=reasoning_effort, label=label,
            retries=retries, retry_backoff_base=retry_backoff_base,
        )

    # ── 4. Pydantic-validated structured output ──────────────────────────

    async def structured(
        self,
        *,
        system: str,
        user: str,
        response_model: Type[T],
        history: list[dict] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        label: str = "structured",
    ) -> T:
        """Validate the model's JSON response against a Pydantic schema.

        OpenAI: uses native `response_format=json_schema`. Anthropic: prompts
        for JSON, strips fences, then validates. Raises Pydantic ValidationError
        on schema mismatch (caller catches if it wants fallback behavior).
        """
        schema = response_model.model_json_schema()

        if self.provider == "anthropic":
            # Anthropic has no native schema enforcement — coerce via prompt
            # and post-validate.
            sys_with_schema = (
                (system + "\n\n" if system else "")
                + "Respond with a JSON object that exactly matches this schema:\n"
                + json.dumps(schema, indent=2)
                + "\nOutput only the JSON object. No prose, no code fences."
            )
            text = await self.complete(
                system=sys_with_schema, user=user, history=history,
                json_mode=True, temperature=temperature, max_tokens=max_tokens,
                label=label, extra_metadata={"schema": response_model.__name__},
            )
            return response_model.model_validate_json(text)

        # OpenAI native json_schema response format.
        temp = self.temperature if temperature is None else temperature
        mt = self._resolve_max_tokens(max_tokens)
        api_key = require_key("OPENAI_API_KEY", provider_label="openai")
        client = _async_openai_client(api_key)

        from core.portkey import portkey_extra_headers
        pk_headers = portkey_extra_headers("openai")
        from core.portkey_context import push_metadata
        push_metadata(schema=response_model.__name__)

        msgs: list[dict] = []
        if system:
            msgs.append({"role": "system", "content": system})
        msgs.extend(history or [])
        msgs.append({"role": "user", "content": user})

        create_kwargs: dict = {
            "model": self.model,
            "messages": msgs,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": response_model.__name__,
                    "schema": schema,
                    "strict": False,
                },
            },
        }
        if supports_custom_temperature(self.model):
            create_kwargs["temperature"] = temp
        if pk_headers:
            create_kwargs["extra_headers"] = pk_headers
        if mt:
            create_kwargs["max_tokens"] = mt

        t0 = time.monotonic()
        resp = await asyncio.wait_for(
            client.chat.completions.create(**create_kwargs),
            timeout=self.timeout,
        )
        content = (resp.choices[0].message.content or "{}") if resp.choices else "{}"
        self._record(resp, "openai", label, t0, extra={"schema": response_model.__name__})
        return response_model.model_validate_json(content)

    # ─────────────────────────────────────────────────────────────────────
    # Provider-specific implementations (private — call sites go through
    # the public methods above so provider-switch logic lives in one place).
    # ─────────────────────────────────────────────────────────────────────

    async def _openai_complete(
        self, *, system: str, user: str, history: list[dict] | None,
        json_mode: bool, reasoning_effort: str | None, temperature: float,
        max_tokens: int, timeout: float, label: str,
        extra_metadata: dict | None,
    ) -> str:
        api_key = require_key("OPENAI_API_KEY", provider_label="openai")
        client = _async_openai_client(api_key)

        msgs: list[dict] = []
        if system:
            msgs.append({"role": "system", "content": system})
        msgs.extend(history or [])
        if user:
            msgs.append({"role": "user", "content": user})

        kwargs: dict = {"model": self.model, "messages": msgs}
        if supports_custom_temperature(self.model):
            kwargs["temperature"] = temperature
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if reasoning_effort and self.model.startswith("gpt-5"):
            eff = reasoning_effort
            if eff == "minimal" and self.model in ("gpt-5.4", "gpt-5.5"):
                eff = "low"
            kwargs["reasoning_effort"] = eff
        if max_tokens:
            # gpt-5 family rejects `max_tokens`; use `max_completion_tokens`.
            param = "max_completion_tokens" if self.model.startswith("gpt-5") else "max_tokens"
            kwargs[param] = max_tokens

        from core.portkey import portkey_extra_headers
        pk_headers = portkey_extra_headers("openai")
        if pk_headers:
            kwargs["extra_headers"] = pk_headers
        if extra_metadata:
            from core.portkey_context import push_metadata
            push_metadata(**extra_metadata)

        t0 = time.monotonic()
        resp = await asyncio.wait_for(
            client.chat.completions.create(**kwargs),
            timeout=timeout,
        )
        text = (resp.choices[0].message.content or "") if resp.choices else ""
        self._record(resp, "openai", label, t0)
        return text

    async def _anthropic_complete(
        self, *, system: str, user: str, history: list[dict] | None,
        json_mode: bool, temperature: float, max_tokens: int,
        timeout: float, label: str, extra_metadata: dict | None,
    ) -> str:
        api_key = require_key("ANTHROPIC_API_KEY", provider_label="anthropic")
        client = _async_anthropic_client(api_key)

        sys_prompt = system or ""
        if json_mode:
            sys_prompt = (
                (sys_prompt + "\n\n" if sys_prompt else "")
                + "Respond with a single JSON object only. No prose, no code fences."
            )

        # Anthropic messages — flatten history + user. Role alternation is
        # the caller's responsibility for history-bearing calls; for simple
        # complete() with one user message we just send it.
        msgs: list[dict] = list(history or [])
        if user:
            msgs.append({"role": "user", "content": user})

        kwargs: dict = dict(
            model=self.model,
            max_tokens=max_tokens,
            temperature=temperature if supports_custom_temperature(self.model) else 1.0,
            system=sys_prompt,
            messages=msgs,
        )

        from core.portkey import portkey_extra_headers
        pk_headers = portkey_extra_headers("anthropic")
        if pk_headers:
            kwargs["extra_headers"] = pk_headers
        if extra_metadata:
            from core.portkey_context import push_metadata
            push_metadata(**extra_metadata)

        t0 = time.monotonic()
        resp = await asyncio.wait_for(
            client.messages.create(**kwargs),
            timeout=timeout,
        )

        text_parts = []
        for block in (resp.content or []):
            t = getattr(block, "text", None)
            if t:
                text_parts.append(t)
        text = "".join(text_parts)

        if json_mode and text:
            text = _strip_code_fences(text)

        self._record(resp, "anthropic", label, t0)
        return text

    async def _openai_stream(
        self, *, system: str, user: str, on_chunk, history: list[dict] | None,
        temperature: float, max_tokens: int, label: str,
        extra_metadata: dict | None,
    ) -> str:
        api_key = require_key("OPENAI_API_KEY", provider_label="openai")
        client = _async_openai_client(api_key)

        msgs: list[dict] = []
        if system:
            msgs.append({"role": "system", "content": system})
        msgs.extend(history or [])
        if user:
            msgs.append({"role": "user", "content": user})

        kwargs: dict = dict(
            model=self.model, messages=msgs,
            stream=True, stream_options={"include_usage": True},
        )
        if supports_custom_temperature(self.model):
            kwargs["temperature"] = temperature
        if max_tokens:
            # gpt-5 family rejects `max_tokens`; use `max_completion_tokens`.
            param = "max_completion_tokens" if self.model.startswith("gpt-5") else "max_tokens"
            kwargs[param] = max_tokens

        from core.portkey import portkey_extra_headers
        pk_headers = portkey_extra_headers("openai")
        if pk_headers:
            kwargs["extra_headers"] = pk_headers
        if extra_metadata:
            from core.portkey_context import push_metadata
            push_metadata(**extra_metadata)

        t0 = time.monotonic()
        stream = await client.chat.completions.create(**kwargs)
        full = ""
        usage = None
        async for chunk in stream:
            if chunk.choices and chunk.choices[0].delta:
                delta = chunk.choices[0].delta.content or ""
                if delta:
                    full += delta
                    await _emit(on_chunk, delta)
            if getattr(chunk, "usage", None):
                usage = chunk.usage
        self._record_usage_obj(usage, "openai", label, t0)
        return full

    async def _anthropic_stream(
        self, *, system: str, user: str, on_chunk, history: list[dict] | None,
        temperature: float, max_tokens: int, label: str,
        extra_metadata: dict | None,
    ) -> str:
        api_key = require_key("ANTHROPIC_API_KEY", provider_label="anthropic")
        client = _async_anthropic_client(api_key)

        msgs: list[dict] = list(history or [])
        if user:
            msgs.append({"role": "user", "content": user})

        stream_kwargs: dict = dict(
            model=self.model,
            max_tokens=max_tokens,
            temperature=temperature if supports_custom_temperature(self.model) else 1.0,
            system=system or "",
            messages=msgs,
        )

        from core.portkey import portkey_extra_headers
        pk_headers = portkey_extra_headers("anthropic")
        if pk_headers:
            stream_kwargs["extra_headers"] = pk_headers
        if extra_metadata:
            from core.portkey_context import push_metadata
            push_metadata(**extra_metadata)

        t0 = time.monotonic()
        full = ""
        usage_obj = None
        async with client.messages.stream(**stream_kwargs) as stream:
            async for chunk in stream.text_stream:
                full += chunk
                await _emit(on_chunk, chunk)
            final = await stream.get_final_message()
            usage_obj = getattr(final, "usage", None)
        self._record_anthropic_usage(usage_obj, label, t0)
        return full

    async def _openai_stream_with_tools(
        self, *, system: str, messages: list[dict], tools: list[dict],
        tool_choice: str | dict, on_text_chunk, cancel_check,
        temperature: float, max_tokens: int,
        reasoning_effort: str | None, label: str,
        retries: int, retry_backoff_base: float,
    ) -> ToolStreamResult:
        api_key = require_key("OPENAI_API_KEY", provider_label="openai")
        client = _async_openai_client(api_key)

        msgs: list[dict] = []
        if system:
            msgs.append({"role": "system", "content": system})
        msgs.extend(messages)

        kwargs: dict = dict(
            model=self.model, messages=msgs,
            tools=tools, tool_choice=tool_choice,
            stream=True, stream_options={"include_usage": True},
        )
        if supports_custom_temperature(self.model):
            kwargs["temperature"] = temperature
        if max_tokens:
            # gpt-5 family rejects `max_tokens`; use `max_completion_tokens`.
            param = "max_completion_tokens" if self.model.startswith("gpt-5") else "max_tokens"
            kwargs[param] = max_tokens
        # OpenAI's /v1/chat/completions REJECTS `reasoning_effort` for
        # gpt-5.4 / gpt-5.5 when function tools are present (returns 400
        # "Function tools with reasoning_effort are not supported for
        # gpt-5.4 in /v1/chat/completions. Please use /v1/responses
        # instead."). The agent loop ALWAYS sends tools, so for those two
        # models we must drop the param. gpt-5 / gpt-5-mini / gpt-5-nano
        # still accept it alongside tools on chat.completions.
        if reasoning_effort and self.model.startswith("gpt-5") and self.model not in ("gpt-5.4", "gpt-5.5"):
            kwargs["reasoning_effort"] = reasoning_effort

        from core.portkey import portkey_extra_headers
        pk_headers = portkey_extra_headers("openai")
        if pk_headers:
            kwargs["extra_headers"] = pk_headers

        # Retry the initial connect — once the stream starts we can't safely
        # retry (chunks are already in the user's UI).
        t0 = time.monotonic()
        stream = None
        last_err: Exception | None = None
        for attempt in range(max(1, retries)):
            try:
                stream = await client.chat.completions.create(**kwargs)
                break
            except Exception as e:
                last_err = e
                if attempt < retries - 1:
                    await asyncio.sleep(retry_backoff_base ** attempt)
        if stream is None and last_err is not None:
            raise last_err

        text = ""
        tool_use_buf: dict[int, dict] = {}
        stop_reason = ""
        usage = None
        cancelled = False

        async for chunk in stream:
            # Mid-stream cancellation. Closing the iterator drops the
            # underlying HTTP connection so the model stops generating.
            if cancel_check and cancel_check():
                cancelled = True
                try:
                    await stream.close()
                except Exception:
                    pass
                break
            if chunk.choices:
                choice = chunk.choices[0]
                d = choice.delta
                if d and d.content:
                    text += d.content
                    await _emit(on_text_chunk, d.content)
                if d and getattr(d, "tool_calls", None):
                    for tc in d.tool_calls:
                        idx = tc.index
                        slot = tool_use_buf.setdefault(idx, {"id": "", "name": "", "args": ""})
                        if tc.id:
                            slot["id"] = tc.id
                        if tc.function and tc.function.name:
                            slot["name"] = tc.function.name
                        if tc.function and tc.function.arguments:
                            slot["args"] += tc.function.arguments
                if choice.finish_reason:
                    stop_reason = choice.finish_reason
            if getattr(chunk, "usage", None):
                usage = chunk.usage

        tool_uses = []
        for idx in sorted(tool_use_buf.keys()):
            slot = tool_use_buf[idx]
            try:
                args = json.loads(slot["args"]) if slot["args"] else {}
            except Exception:
                args = {"_raw": slot["args"]}
            tool_uses.append({"id": slot["id"], "name": slot["name"], "input": args})

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        result = ToolStreamResult(
            text=text, tool_uses=tool_uses, stop_reason=stop_reason,
            usage={
                "prompt_tokens": getattr(usage, "prompt_tokens", None) if usage else None,
                "completion_tokens": getattr(usage, "completion_tokens", None) if usage else None,
                "total_tokens": getattr(usage, "total_tokens", None) if usage else None,
            },
            elapsed_ms=elapsed_ms,
            cancelled=cancelled,
        )
        self._record_usage_obj(usage, "openai", label, t0)
        return result

    async def _anthropic_stream_with_tools(
        self, *, system: str, messages: list[dict], tools: list[dict],
        tool_choice: str | dict, on_text_chunk, cancel_check,
        temperature: float, max_tokens: int, label: str,
        retries: int, retry_backoff_base: float,
    ) -> ToolStreamResult:
        api_key = require_key("ANTHROPIC_API_KEY", provider_label="anthropic")
        client = _async_anthropic_client(api_key)

        # Anthropic tool_choice shape differs from OpenAI's. Accept either
        # string ("auto"/"any"/"none") or dict.
        tc: Any = tool_choice
        if isinstance(tool_choice, str):
            mapping = {"auto": {"type": "auto"}, "any": {"type": "any"}, "none": {"type": "none"}}
            tc = mapping.get(tool_choice, {"type": "auto"})

        # Prompt caching: mark the system prompt + the last tool definition
        # with `cache_control: ephemeral` so Anthropic caches everything from
        # the start of the request up to (and including) the tools block.
        # The agent loop reuses the same system prompt + tools across all
        # iterations within ~5min, so the cache read-rate is high. Reads cost
        # 10% of normal input, writes cost 1.25x — net 30-50% input savings
        # on multi-iteration loops. Portkey passes cache_control through
        # transparently for the direct-Anthropic route.
        sys_param: Any = system or ""
        if sys_param and len(sys_param) > 4000:  # only worth caching past ~1k tokens
            sys_param = [{
                "type": "text",
                "text": sys_param,
                "cache_control": {"type": "ephemeral"},
            }]
        tools_param: Any = tools
        if tools:
            # Copy + tag the last tool with cache_control. Anthropic treats
            # this as "cache everything up to and including this block".
            tools_param = list(tools)
            tools_param[-1] = {**tools_param[-1], "cache_control": {"type": "ephemeral"}}

        stream_kwargs: dict = dict(
            model=self.model,
            max_tokens=max_tokens,
            temperature=temperature if supports_custom_temperature(self.model) else 1.0,
            system=sys_param,
            messages=messages,
            tools=tools_param,
            tool_choice=tc,
        )

        from core.portkey import portkey_extra_headers
        pk_headers = portkey_extra_headers("anthropic")
        if pk_headers:
            stream_kwargs["extra_headers"] = pk_headers

        t0 = time.monotonic()
        text = ""
        tool_uses: list[dict] = []
        stop_reason = ""
        usage_obj = None
        cancelled = False

        # Retry the initial connect — anthropic SDK raises before any chunks
        # land, so this is safe.
        last_err: Exception | None = None
        for attempt in range(max(1, retries)):
            try:
                async with client.messages.stream(**stream_kwargs) as stream:
                    async for event in stream:
                        if cancel_check and cancel_check():
                            cancelled = True
                            break
                        if event.type == "content_block_delta":
                            d = event.delta
                            if getattr(d, "type", "") == "text_delta" and d.text:
                                text += d.text
                                await _emit(on_text_chunk, d.text)
                    if not cancelled:
                        final = await stream.get_final_message()
                        stop_reason = final.stop_reason or ""
                        usage_obj = getattr(final, "usage", None)
                        for block in (final.content or []):
                            if getattr(block, "type", "") == "tool_use":
                                tool_uses.append({
                                    "id": getattr(block, "id", ""),
                                    "name": getattr(block, "name", ""),
                                    "input": getattr(block, "input", {}) or {},
                                })
                break  # success
            except Exception as e:
                last_err = e
                if attempt < retries - 1:
                    await asyncio.sleep(retry_backoff_base ** attempt)
        else:
            if last_err is not None:
                raise last_err

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        result = ToolStreamResult(
            text=text, tool_uses=tool_uses, stop_reason=stop_reason,
            usage={
                "prompt_tokens": getattr(usage_obj, "input_tokens", None) if usage_obj else None,
                "completion_tokens": getattr(usage_obj, "output_tokens", None) if usage_obj else None,
                "total_tokens": (
                    (getattr(usage_obj, "input_tokens", 0) or 0)
                    + (getattr(usage_obj, "output_tokens", 0) or 0)
                ) if usage_obj else None,
            },
            elapsed_ms=elapsed_ms,
            cancelled=cancelled,
        )
        self._record_anthropic_usage(usage_obj, label, t0)
        return result

    # ── Usage logging helpers ─────────────────────────────────────────────

    def _record(self, resp, provider: str, label: str, t0: float, *, extra: dict | None = None) -> None:
        """Record usage from a non-streaming OpenAI/Anthropic response."""
        try:
            from services.llm import record_llm_usage
            u = getattr(resp, "usage", None)
            if u is None:
                return
            if provider == "anthropic":
                pt = getattr(u, "input_tokens", None)
                ct = getattr(u, "output_tokens", None)
                tt = ((pt or 0) + (ct or 0)) or None
            else:
                pt = getattr(u, "prompt_tokens", None)
                ct = getattr(u, "completion_tokens", None)
                tt = getattr(u, "total_tokens", None)
            # Mark this call as "from the LLM client's internal logger"
            # so record_llm_usage knows it's safe to write to the
            # token_usage Postgres table (the agent loop's manual
            # log_token_usage path doesn't pass this flag, preventing
            # double-counting). Callers that go DIRECT to LLM.complete*
            # (deep_analysis, chat_title, etc.) don't have a separate
            # log_token_usage call so this is the only place those
            # tokens reach the user dashboard.
            merged_extra = dict(extra or {})
            merged_extra["from_stream_internal"] = True
            record_llm_usage(
                provider=provider, model=self.model, label=label,
                prompt_tokens=pt, completion_tokens=ct, total_tokens=tt,
                elapsed_s=round(time.monotonic() - t0, 3),
                extra=merged_extra,
            )
            self._enrich_llm_calls(pt, ct, tt)
        except Exception:
            pass

    def _record_usage_obj(self, usage, provider: str, label: str, t0: float) -> None:
        """Record from a stream-collected usage object (same shape as
        OpenAI's non-stream `response.usage`)."""
        if usage is None:
            return
        try:
            from services.llm import record_llm_usage
            pt = getattr(usage, "prompt_tokens", None)
            ct = getattr(usage, "completion_tokens", None)
            tt = getattr(usage, "total_tokens", None)
            record_llm_usage(
                provider=provider, model=self.model, label=label,
                prompt_tokens=pt, completion_tokens=ct, total_tokens=tt,
                elapsed_s=round(time.monotonic() - t0, 3),
                extra={"from_stream_internal": True},
            )
            self._enrich_llm_calls(pt, ct, tt)
        except Exception:
            pass

    def _record_anthropic_usage(self, usage, label: str, t0: float) -> None:
        """Anthropic-specific usage attribute names."""
        if usage is None:
            return
        try:
            from services.llm import record_llm_usage
            pt = getattr(usage, "input_tokens", None)
            ct = getattr(usage, "output_tokens", None)
            tt = ((pt or 0) + (ct or 0)) or None
            record_llm_usage(
                provider="anthropic", model=self.model, label=label,
                prompt_tokens=pt, completion_tokens=ct, total_tokens=tt,
                elapsed_s=round(time.monotonic() - t0, 3),
                extra={"from_stream_internal": True},
            )
            self._enrich_llm_calls(pt, ct, tt)
        except Exception:
            pass

    def _enrich_llm_calls(self, pt, ct, tt) -> None:
        """Fill in token columns on the most-recent llm_calls row for the
        current Portkey trace_id. Writes to noteweave_observability.llm_calls
        ONLY — never touches the billing path (token_usage). Always safe.
        """
        try:
            from core.portkey_context import get_trace_id
            from core.llm_call_log import enrich_llm_call_tokens
            trace_id = get_trace_id()
            if not trace_id:
                return
            enrich_llm_call_tokens(
                trace_id=trace_id,
                prompt_tokens=pt,
                completion_tokens=ct,
                total_tokens=tt,
                model=self.model,
            )
        except Exception:
            pass


# ── Module-level helpers ────────────────────────────────────────────────────


def _strip_code_fences(text: str) -> str:
    """Strip ```json ... ``` fences from a Claude JSON-mode response."""
    stripped = text.strip()
    if not stripped.startswith("```"):
        return text
    lines = stripped.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines).strip()


async def _emit(on_chunk, delta: str) -> None:
    """Call `on_chunk(delta)` whether it's sync or async. No-op when None."""
    if on_chunk is None or not delta:
        return
    try:
        result = on_chunk(delta)
        if asyncio.iscoroutine(result):
            await result
    except Exception:
        # Streaming chunks failing on the consumer side should not break
        # the stream; the caller has already received the bytes.
        logger.exception("LLM.stream: on_chunk raised — continuing")
