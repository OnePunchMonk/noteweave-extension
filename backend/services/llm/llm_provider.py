"""
core/llm_provider.py
====================
Unified, provider-agnostic LLM client.

This is the ONLY place in the codebase that talks to LLM APIs.
All modules use LLMProvider — no inline API calls anywhere.

Supports: openai | anthropic | gemini

Design principles:
    - Single Responsibility: one class, one job (text-in/text-out)
    - Open/Closed: add new providers without modifying existing code
    - Dependency Inversion: callers depend on LLMProvider interface, not SDK details

Usage:
    from services.llm import LLMProvider, AppConfig
    provider = LLMProvider.from_config(config, config.analysis.llm)
    response = provider.complete(system_prompt, user_prompt)
"""

from __future__ import annotations

import json
import logging
import time
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .config import AppConfig, LLMModelConfig

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Usage tracking context
# ---------------------------------------------------------------------------
# Set this before any LLM calls in a pipeline run so that every call appends
# a record to runs/<session_id>/llm_usage.jsonl automatically.
#
# Usage:
#   from services.llm.llm_provider import set_usage_context
#   set_usage_context(session_id="abc123", runs_dir=Path("runs"))
#
_usage_ctx: ContextVar[Optional[Dict[str, Any]]] = ContextVar("_usage_ctx", default=None)


def set_usage_context(session_id: str, runs_dir: Path) -> None:
    """Activate per-call token logging for the current async/thread context."""
    _usage_ctx.set({"session_id": session_id, "runs_dir": Path(runs_dir)})


def clear_usage_context() -> None:
    """Deactivate token logging."""
    _usage_ctx.set(None)


def record_llm_usage(
    *,
    provider: str,
    model: str,
    label: str,
    prompt_tokens: Optional[int],
    completion_tokens: Optional[int],
    total_tokens: Optional[int],
    elapsed_s: float,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    """Write one record to runs/<session_id>/llm_usage.jsonl if usage context is set.

    Module-level so direct-SDK callsites (agent ReACT loops, fusion rerank,
    chat_title generator, etc) can record usage without instantiating an
    LLMProvider. Reads `_usage_ctx` for session_id + runs_dir; no-op if
    context wasn't set (e.g. CLI scripts, test runners).

    The agent loops bypass LLMProvider for streaming reasons (per-chunk text
    delta to the webview can't go through the synchronous provider).
    Without this helper, none of those calls would be billed-and-tracked.

    Fields mirror what `LLMProvider._log_usage` writes so a single
    log-aggregator can read all calls uniformly.
    """
    ctx = _usage_ctx.get()
    if not ctx:
        return
    record: Dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "session_id": ctx["session_id"],
        "provider": provider,
        "model": model,
        "label": label or "unlabelled",
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "elapsed_s": elapsed_s,
    }
    if extra:
        # Caller-provided extras (e.g. iteration number, agent name).
        # Don't let extra keys clobber the canonical ones.
        for k, v in extra.items():
            record.setdefault(k, v)
    try:
        log_path = ctx["runs_dir"] / ctx["session_id"] / "llm_usage.jsonl"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
    except Exception as e:
        logger.warning("Failed to write llm_usage.jsonl: %s", e)


class LLMProvider:
    """
    Provider-agnostic text completion client.

    Instantiate via from_config() for proper key resolution,
    or directly with explicit parameters.
    """

    def __init__(
        self,
        provider: str,
        model: str,
        api_key: str = "",
        temperature: float = 0.0,
        max_tokens: int = 4096,
        max_retries: int = 3,
        retry_backoff: float = 2.0,
    ):
        self.provider = provider.lower()
        self.model = model
        self.api_key = api_key
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.max_retries = max_retries
        self.retry_backoff = retry_backoff
        self._validate_provider()

    @classmethod
    def from_config(
        cls,
        app_config: AppConfig,
        llm_config: LLMModelConfig,
        max_retries: int = 3,
        retry_backoff: float = 2.0,
    ) -> "LLMProvider":
        """
        Create an LLMProvider from AppConfig + LLMModelConfig.

        Resolves API key from AppConfig.api_keys based on provider name.
        """
        return cls(
            provider=llm_config.provider,
            model=llm_config.model,
            api_key=app_config.get_api_key(llm_config.provider),
            temperature=llm_config.temperature,
            max_tokens=llm_config.max_tokens,
            max_retries=max_retries,
            retry_backoff=retry_backoff,
        )

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def complete(self, system: str, user: str, *, call_label: str = "") -> str:
        """
        Single system+user turn with automatic retry.

        Returns:
            Raw text response from the model.

        Raises:
            RuntimeError: If all retries fail.
        """
        last_error = None
        for attempt in range(1, self.max_retries + 1):
            try:
                logger.debug(
                    "[%s/%s] attempt %d/%d",
                    self.provider, self.model, attempt, self.max_retries,
                )
                t0 = time.time()
                result, usage = self._dispatch(system, user)
                elapsed = time.time() - t0
                logger.info(
                    "[%s/%s] %d chars in %.1fs",
                    self.provider, self.model, len(result), elapsed,
                )
                self._log_usage(
                    call_label=call_label,
                    system_chars=len(system),
                    user_chars=len(user),
                    response_chars=len(result),
                    elapsed_s=round(elapsed, 2),
                    usage=usage,
                )
                return result
            except Exception as e:
                last_error = e
                logger.warning(
                    "[%s/%s] attempt %d failed: %s",
                    self.provider, self.model, attempt, e,
                )
                if attempt < self.max_retries:
                    sleep_time = self.retry_backoff * attempt
                    err_text = str(e).lower()
                    if self.provider == "anthropic" and (
                        "rate limit" in err_text
                        or "rate_limit" in err_text
                        or "429" in err_text
                        or "tokens per minute" in err_text
                    ):
                        sleep_time = max(sleep_time, 60.0)
                        logger.warning(
                            "[%s/%s] Anthropic rate limit detected, backing off %.0fs",
                            self.provider,
                            self.model,
                            sleep_time,
                        )
                    time.sleep(sleep_time)

        raise RuntimeError(
            f"[{self.provider}/{self.model}] All {self.max_retries} retries failed. "
            f"Last error: {last_error}"
        )

    def complete_raw(self, prompt: str) -> str:
        """
        Single-prompt completion (no system/user split).
        Useful for providers that don't distinguish roles.
        """
        return self.complete(system="", user=prompt)

    def complete_stream(
        self,
        system: str,
        user: str,
        on_chunk,
        *,
        call_label: str = "",
    ) -> str:
        """
        Streaming variant: fires `on_chunk(str)` for each text delta, then
        returns the full assembled response.

        No retry — caller should fall back to `complete()` on error (or
        just surface the error). Streaming retries are tricky because we'd
        re-emit already-delivered chunks.
        """
        if not callable(on_chunk):
            return self.complete(system, user, call_label=call_label)

        t0 = time.time()
        try:
            if self.provider == "anthropic":
                text, usage = self._stream_anthropic(system, user, on_chunk)
            elif self.provider == "openai":
                text, usage = self._stream_openai(system, user, on_chunk)
            else:
                # Gemini / others — fall back to non-stream, deliver at end
                text, usage = self._dispatch(system, user)
                if text:
                    on_chunk(text)
        except Exception as e:
            logger.warning(
                "[%s/%s] stream failed, falling back to non-streaming: %s",
                self.provider, self.model, e,
            )
            text = self.complete(system, user, call_label=call_label)
            return text

        elapsed = time.time() - t0
        logger.info(
            "[%s/%s] streamed %d chars in %.1fs",
            self.provider, self.model, len(text), elapsed,
        )
        self._log_usage(
            call_label=call_label,
            system_chars=len(system),
            user_chars=len(user),
            response_chars=len(text),
            elapsed_s=round(elapsed, 2),
            usage=usage,
        )
        return text

    def complete_with_continuation(
        self,
        system: str,
        user: str,
        *,
        call_label: str = "",
        on_chunk=None,
        max_continuations: int = 5,
        sentinel: str = "[[END]]",
    ) -> str:
        """
        Generate a long response that may exceed `max_tokens` per call.

        Asks the model to end with `sentinel` when finished. If the response
        comes back without the sentinel, treats it as truncated and continues
        the generation by re-prompting with the partial text and asking the
        model to resume exactly where it stopped.

        Streams via `on_chunk` if provided. The `sentinel` is filtered out
        of the streamed output and the returned text.

        Args:
            system: System prompt (kept identical across continuations).
            user:   User prompt. The continuation instruction is appended
                    on the first call so the model knows to emit `sentinel`.
            call_label: Logged per call (suffixed with .partN for parts >0).
            on_chunk: Optional streaming callback; receives sentinel-free deltas.
            max_continuations: Hard cap on continuation calls (prevents runaway).
            sentinel: Marker the model emits when complete.

        Returns:
            Concatenated text with the sentinel stripped.
        """
        instr = (
            f"\n\nIMPORTANT: When you are completely finished with your full response, "
            f"end your output with the literal token {sentinel} on its own line. "
            f"Do not emit {sentinel} until the response is fully complete."
        )
        full_user = user + instr

        accumulated = ""
        for part in range(max_continuations + 1):
            label = f"{call_label}.part{part}" if part > 0 else call_label

            if part == 0:
                prompt_user = full_user
            else:
                prompt_user = (
                    f"{full_user}\n\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"PARTIAL RESPONSE SO FAR (you were cut off due to length limits):\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"{accumulated}\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"Resume writing exactly from where the partial response above ends. "
                    f"Do not repeat any content already written. Do not restart sections. "
                    f"Continue mid-sentence if you stopped mid-sentence. "
                    f"End with {sentinel} on its own line when fully done."
                )

            if on_chunk is not None and callable(on_chunk):
                buffer = {"text": "", "sentinel_seen": False}

                def _filtered_on_chunk(delta: str) -> None:
                    if buffer["sentinel_seen"]:
                        return
                    buffer["text"] += delta
                    safe_emit_upto = len(buffer["text"]) - len(sentinel)
                    if safe_emit_upto < 0:
                        safe_emit_upto = 0
                    already_emitted = buffer.get("emitted_chars", 0)
                    if safe_emit_upto > already_emitted:
                        emit_slice = buffer["text"][already_emitted:safe_emit_upto]
                        buffer["emitted_chars"] = safe_emit_upto
                        if emit_slice:
                            on_chunk(emit_slice)

                chunk_text = self.complete_stream(
                    system=system, user=prompt_user, on_chunk=_filtered_on_chunk,
                    call_label=label,
                )
                # Flush any tail beyond what we already emitted, minus sentinel.
                tail = chunk_text
                stripped = tail.rstrip()
                if stripped.endswith(sentinel):
                    finished = True
                    body = stripped[: -len(sentinel)].rstrip()
                else:
                    finished = False
                    body = chunk_text
                already_emitted = buffer.get("emitted_chars", 0)
                if len(body) > already_emitted:
                    on_chunk(body[already_emitted:])
            else:
                chunk_text = self.complete(
                    system=system, user=prompt_user, call_label=label,
                )
                stripped = chunk_text.rstrip()
                if stripped.endswith(sentinel):
                    finished = True
                    body = stripped[: -len(sentinel)].rstrip()
                else:
                    finished = False
                    body = chunk_text

            if accumulated and body:
                accumulated = accumulated.rstrip() + "\n" + body.lstrip()
            else:
                accumulated = body

            logger.info(
                "[%s/%s] continuation part=%d body_chars=%d total=%d finished=%s",
                self.provider, self.model, part, len(body), len(accumulated), finished,
            )

            if finished:
                return accumulated

        logger.warning(
            "[%s/%s] continuation hit max_continuations=%d without sentinel; "
            "returning %d chars",
            self.provider, self.model, max_continuations, len(accumulated),
        )
        return accumulated

    def _stream_openai(self, system: str, user: str, on_chunk) -> Tuple[str, Dict[str, Any]]:
        import openai
        from core.portkey import portkey_openai_kwargs, portkey_extra_headers

        client = openai.OpenAI(api_key=self.api_key, **portkey_openai_kwargs(self.api_key))
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": user})

        kwargs = dict(
            model=self.model,
            temperature=self.temperature,
            messages=messages,
            stream=True,
            stream_options={"include_usage": True},
        )
        # Inherit the Portkey trace from whatever ContextVar is bound (set by
        # pipeline_job for chat sessions; empty for direct script calls).
        _pk_headers = portkey_extra_headers()
        if _pk_headers:
            kwargs["extra_headers"] = _pk_headers
        try:
            resp = client.chat.completions.create(
                **kwargs, max_completion_tokens=self.max_tokens
            )
        except openai.BadRequestError as e:
            if "max_completion_tokens" in str(e):
                resp = client.chat.completions.create(
                    **kwargs, max_tokens=self.max_tokens
                )
            else:
                raise

        full = []
        usage_data = None
        for chunk in resp:
            if getattr(chunk, "usage", None):
                usage_data = chunk.usage
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta and delta.content:
                full.append(delta.content)
                try:
                    on_chunk(delta.content)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except Exception as cb_err:
                    # CancelledError signals user-initiated Stop — propagate
                    # to abort the stream. Other exceptions are likely a
                    # bug in the chunk handler; don't kill streaming for
                    # those, but do log so they're not silent.
                    import asyncio as _asyncio
                    if isinstance(cb_err, _asyncio.CancelledError):
                        raise
                    pass
        text = "".join(full).strip()
        u = usage_data or {}
        usage = {
            "prompt_tokens": getattr(u, "prompt_tokens", None),
            "completion_tokens": getattr(u, "completion_tokens", None),
            "total_tokens": getattr(u, "total_tokens", None),
        }
        return text, usage

    def _stream_anthropic(self, system: str, user: str, on_chunk) -> Tuple[str, Dict[str, Any]]:
        import anthropic

        client = anthropic.Anthropic(api_key=self.api_key)
        full_text = ""
        with client.messages.stream(
            model=self.model,
            max_tokens=self.max_tokens,
            temperature=self.temperature,
            system=system or "You are a helpful assistant.",
            messages=[{"role": "user", "content": user}],
        ) as stream:
            for chunk in stream.text_stream:
                full_text += chunk
                try:
                    on_chunk(chunk)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except Exception as cb_err:
                    # See _stream_openai for why CancelledError must escape.
                    import asyncio as _asyncio
                    if isinstance(cb_err, _asyncio.CancelledError):
                        raise
                    pass
            final = stream.get_final_message()
        u = final.usage or None
        usage = {
            "prompt_tokens": getattr(u, "input_tokens", None),
            "completion_tokens": getattr(u, "output_tokens", None),
            "total_tokens": (
                (getattr(u, "input_tokens", 0) or 0) + (getattr(u, "output_tokens", 0) or 0)
            ) if u else None,
        }
        return full_text, usage

    @property
    def display_name(self) -> str:
        return f"{self.provider}/{self.model}"

    # ------------------------------------------------------------------
    # Provider dispatch
    # ------------------------------------------------------------------

    def _dispatch(self, system: str, user: str) -> Tuple[str, Dict[str, Any]]:
        """Route to the appropriate provider implementation."""
        dispatch = {
            "openai": self._call_openai,
            "anthropic": self._call_anthropic,
            "gemini": self._call_gemini,
        }
        fn = dispatch.get(self.provider)
        if not fn:
            raise ValueError(f"Unknown provider: {self.provider}")
        return fn(system, user)

    def _call_openai(self, system: str, user: str) -> Tuple[str, Dict[str, Any]]:
        import openai
        from core.portkey import portkey_openai_kwargs, portkey_extra_headers

        client = openai.OpenAI(api_key=self.api_key, **portkey_openai_kwargs(self.api_key))
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": user})

        kwargs = dict(
            model=self.model,
            temperature=self.temperature,
            messages=messages,
        )
        _pk_headers = portkey_extra_headers()
        if _pk_headers:
            kwargs["extra_headers"] = _pk_headers
        try:
            resp = client.chat.completions.create(
                **kwargs, max_completion_tokens=self.max_tokens
            )
        except openai.BadRequestError as e:
            if "max_completion_tokens" in str(e):
                resp = client.chat.completions.create(
                    **kwargs, max_tokens=self.max_tokens
                )
            else:
                raise
        text = resp.choices[0].message.content.strip()
        u = resp.usage or {}
        usage = {
            "prompt_tokens": getattr(u, "prompt_tokens", None),
            "completion_tokens": getattr(u, "completion_tokens", None),
            "total_tokens": getattr(u, "total_tokens", None),
        }
        return text, usage

    def _call_anthropic(self, system: str, user: str) -> Tuple[str, Dict[str, Any]]:
        import anthropic

        client = anthropic.Anthropic(api_key=self.api_key)
        full_text = ""
        with client.messages.stream(
            model=self.model,
            max_tokens=self.max_tokens,
            temperature=self.temperature,
            system=system or "You are a helpful assistant.",
            messages=[{"role": "user", "content": user}],
        ) as stream:
            for chunk in stream.text_stream:
                full_text += chunk
        final = stream.get_final_message()
        u = getattr(final, "usage", None)
        usage = {
            "prompt_tokens": getattr(u, "input_tokens", None) if u else None,
            "completion_tokens": getattr(u, "output_tokens", None) if u else None,
            "total_tokens": (
                (getattr(u, "input_tokens", 0) or 0) + (getattr(u, "output_tokens", 0) or 0)
            ) if u else None,
        }
        return full_text.strip(), usage

    def _call_gemini(self, system: str, user: str) -> Tuple[str, Dict[str, Any]]:
        import google.generativeai as genai

        genai.configure(api_key=self.api_key)
        model = genai.GenerativeModel(
            model_name=self.model,
            system_instruction=system if system else None,
        )
        gen_cfg = genai.GenerationConfig(
            max_output_tokens=self.max_tokens,
            temperature=self.temperature,
        )
        resp = model.generate_content(user, generation_config=gen_cfg)
        u = getattr(resp, "usage_metadata", None)
        usage = {
            "prompt_tokens": getattr(u, "prompt_token_count", None) if u else None,
            "completion_tokens": getattr(u, "candidates_token_count", None) if u else None,
            "total_tokens": getattr(u, "total_token_count", None) if u else None,
        }
        return resp.text.strip(), usage

    # ------------------------------------------------------------------
    # Usage logging
    # ------------------------------------------------------------------

    def _log_usage(
        self,
        call_label: str,
        system_chars: int,
        user_chars: int,
        response_chars: int,
        elapsed_s: float,
        usage: Dict[str, Any],
    ) -> None:
        """Append one JSON line to runs/<session_id>/llm_usage.jsonl if context is set."""
        ctx = _usage_ctx.get()
        if not ctx:
            return
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "session_id": ctx["session_id"],
            "provider": self.provider,
            "model": self.model,
            "label": call_label or "unlabelled",
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "total_tokens": usage.get("total_tokens"),
            "system_chars": system_chars,
            "user_chars": user_chars,
            "response_chars": response_chars,
            "elapsed_s": elapsed_s,
        }
        try:
            log_path = ctx["runs_dir"] / ctx["session_id"] / "llm_usage.jsonl"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")
        except Exception as e:
            logger.warning("Failed to write llm_usage.jsonl: %s", e)

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def _validate_provider(self) -> None:
        valid = {"openai", "anthropic", "gemini"}
        if self.provider not in valid:
            raise ValueError(
                f"provider must be one of {valid}, got: {self.provider!r}"
            )
