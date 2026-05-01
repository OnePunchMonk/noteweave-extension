"""
search/llm_client.py
====================
Thin, provider-agnostic LLM wrapper for the search pipeline.
Supports: openai | anthropic | gemini

Usage:
    client = LLMClient(provider="openai", model="gpt-5.4", api_key="sk-...")
    response = client.complete(system_prompt, user_prompt)

This is intentionally minimal — just text-in / text-out.
Swap the provider by passing a different provider string.
"""

from __future__ import annotations

import os
from typing import Optional


class LLMClient:
    """
    Provider-agnostic text completion client.

    Args:
        provider:    "openai" | "anthropic" | "gemini"
        model:       Model identifier string (provider-specific)
        api_key:     API key. Falls back to standard env vars if omitted.
        temperature: Sampling temperature (default 0 for determinism)
        max_tokens:  Max output tokens
    """

    def __init__(
        self,
        provider: str,
        model: str,
        api_key: str = "",
        temperature: float = 0.0,
        max_tokens: int = 2048,
    ):
        self.provider = provider.lower()
        self.model = model
        self.api_key = api_key or self._env_key()
        self.temperature = temperature
        self.max_tokens = max_tokens

        self._validate_provider()

    # ------------------------------------------------------------------
    # Public
    # ------------------------------------------------------------------

    def complete(self, system: str, user: str, *, label: str = "search.llm_client") -> str:
        """
        Run a single system+user turn.

        Returns:
            Raw text response from the model.

        Raises:
            RuntimeError: If the API call fails after retries.
        """
        import time as _time
        _t0 = _time.monotonic()
        usage: dict | None = None
        try:
            if self.provider == "openai":
                text, usage = self._openai(system, user)
            elif self.provider == "anthropic":
                text, usage = self._anthropic(system, user)
            elif self.provider == "gemini":
                text, usage = self._gemini(system, user)
            else:
                raise ValueError(f"Unknown provider: {self.provider}")
        finally:
            try:
                from services.llm import record_llm_usage
                if usage:
                    record_llm_usage(
                        provider=self.provider,
                        model=self.model,
                        label=label,
                        prompt_tokens=usage.get("prompt_tokens"),
                        completion_tokens=usage.get("completion_tokens"),
                        total_tokens=usage.get("total_tokens"),
                        elapsed_s=round(_time.monotonic() - _t0, 3),
                    )
            except Exception:
                pass
        return text

    # ------------------------------------------------------------------
    # Provider implementations
    # ------------------------------------------------------------------

    def _openai(self, system: str, user: str) -> tuple[str, dict | None]:
        import openai
        client = openai.OpenAI(api_key=self.api_key)
        # Newer OpenAI models (o-series, gpt-5.x) use max_completion_tokens;
        # older models use max_tokens. Try the new param first, fall back.
        kwargs = dict(
            model=self.model,
            temperature=self.temperature,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        )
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
        u = getattr(resp, "usage", None)
        usage = {
            "prompt_tokens": getattr(u, "prompt_tokens", None),
            "completion_tokens": getattr(u, "completion_tokens", None),
            "total_tokens": getattr(u, "total_tokens", None),
        } if u else None
        return resp.choices[0].message.content.strip(), usage

    def _anthropic(self, system: str, user: str) -> tuple[str, dict | None]:
        import anthropic
        client = anthropic.Anthropic(api_key=self.api_key)
        # Use streaming to avoid the 10-minute timeout on large outputs.
        full_text = ""
        usage: dict | None = None
        with client.messages.stream(
            model=self.model,
            max_tokens=self.max_tokens,
            temperature=self.temperature,
            system=system,
            messages=[{"role": "user", "content": user}],
        ) as stream:
            for chunk in stream.text_stream:
                full_text += chunk
            try:
                final = stream.get_final_message()
                if final and getattr(final, "usage", None):
                    usage = {
                        "prompt_tokens": getattr(final.usage, "input_tokens", None),
                        "completion_tokens": getattr(final.usage, "output_tokens", None),
                        "total_tokens": (
                            (getattr(final.usage, "input_tokens", 0) or 0)
                            + (getattr(final.usage, "output_tokens", 0) or 0)
                        ),
                    }
            except Exception:
                pass
        return full_text.strip(), usage

    def _gemini(self, system: str, user: str) -> tuple[str, dict | None]:
        import google.genai as genai
        client = genai.Client(api_key=self.api_key)
        resp = client.models.generate_content(
            model=self.model,
            contents=f"{system}\n\n{user}",
            config=genai.types.GenerateContentConfig(
                temperature=self.temperature,
                max_output_tokens=self.max_tokens,
            ),
        )
        # Gemini returns usage_metadata with prompt_token_count, etc.
        usage: dict | None = None
        meta = getattr(resp, "usage_metadata", None)
        if meta:
            usage = {
                "prompt_tokens": getattr(meta, "prompt_token_count", None),
                "completion_tokens": getattr(meta, "candidates_token_count", None),
                "total_tokens": getattr(meta, "total_token_count", None),
            }
        return resp.text.strip(), usage

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _env_key(self) -> str:
        mapping = {
            "openai": "OPENAI_API_KEY",
            "anthropic": "ANTHROPIC_API_KEY",
            "gemini": "GEMINI_API_KEY",
        }
        return os.environ.get(mapping.get(self.provider, ""), "")

    def _validate_provider(self) -> None:
        valid = {"openai", "anthropic", "gemini"}
        if self.provider not in valid:
            raise ValueError(f"provider must be one of {valid}, got: {self.provider!r}")
