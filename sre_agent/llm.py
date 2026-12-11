"""Model selection and the one hook every LLM call goes through.

Model, first match wins:
  1. OLLAMA_ENDPOINT set  -> local Ollama (OLLAMA_MODEL, default qwen3:8b)
  2. OPENAI_BASE_URL set  -> any OpenAI-compatible endpoint. Nasiko injects this
                             (plus a token in OPENAI_API_KEY) for deployed agents,
                             so LLM calls go through its router.
  3. otherwise            -> a LiteLLM model string in MODEL (default
                             openai/gpt-6.1-terra). LiteLLM reads the matching key,
                             e.g. OPENAI_API_KEY or ANTHROPIC_API_KEY.

Diagrid's durable CrewAI runner calls `litellm.completion(model=..., messages=...,
tools=...)` inside a Dapr activity and nothing else, so `install()` wraps
`litellm.completion` once to add: the endpoint + key, the reasoning effort, and
the W3C `traceparent` of the A2A request that started the turn (see trace.py).
"""

from __future__ import annotations

import os
import re
from typing import Any

import litellm

from . import trace

DEFAULT_MODEL = "openai/gpt-6.1-terra"  # gpt-5-mini was shut down on 2026-12-11


def model_name() -> str:
    """The LiteLLM model string the agent is configured with."""
    if os.environ.get("OLLAMA_ENDPOINT"):
        return f"ollama/{os.environ.get('OLLAMA_MODEL', 'qwen3:8b')}"
    model = os.environ.get("MODEL", DEFAULT_MODEL)
    if os.environ.get("OPENAI_BASE_URL") and "/" not in model:
        model = f"openai/{model}"
    return model


def describe() -> str:
    base = os.environ.get("OLLAMA_ENDPOINT") or os.environ.get("OPENAI_BASE_URL")
    return f"{model_name()} @ {base}" if base else model_name()


def _reasoning_effort(model: str) -> str | None:
    """REASONING_EFFORT = low (default) | medium | high | xhigh | max | minimal | none.

    Which values a model accepts varies: gpt-6.x takes none..max but not minimal;
    gpt-5 took minimal..high. Sent only to reasoning models (gpt-5*, gpt-6*,
    o1/o3/o4*): non-reasoning models such
    as gpt-4.1-mini reject it. On Nasiko the real model comes from the attached
    LLM config; keep MODEL in step with it (or set REASONING_EFFORT=none)."""
    effort = os.environ.get("REASONING_EFFORT", "low").lower()
    if effort in ("", "none"):
        return None
    if effort not in ("minimal", "low", "medium", "high", "xhigh", "max"):
        raise ValueError(f'REASONING_EFFORT must be low, medium, high, xhigh, max, minimal or none (got "{effort}")')
    return effort if re.match(r"(gpt-[56]|o[134])", model.split("/")[-1]) else None


def completion_kwargs(model: str) -> dict[str, Any]:
    """Extra arguments for litellm.completion, from the environment."""
    kw: dict[str, Any] = {}
    if os.environ.get("OLLAMA_ENDPOINT"):
        kw["api_base"] = os.environ["OLLAMA_ENDPOINT"].removesuffix("/v1")
    elif os.environ.get("OPENAI_BASE_URL"):
        kw["api_base"] = os.environ["OPENAI_BASE_URL"]
        kw["api_key"] = os.environ.get("OPENAI_API_KEY")
    effort = _reasoning_effort(model)
    if effort:
        kw["reasoning_effort"] = effort
    return kw


def with_provider(model: str) -> str:
    """CrewAI strips the provider prefix ("openai/gpt-6.1-terra" -> "gpt-6.1-terra"),
    and Diagrid's LLM activity hands LiteLLM that bare name. LiteLLM only infers
    the provider for models in its bundled list (gpt-5-mini was; gpt-6.1-terra
    isn't: "LLM Provider NOT provided"). Put the configured provider back."""
    if not model or "/" in model:
        return model
    configured = model_name()
    provider, _, name = configured.partition("/")
    return f"{provider}/{model}" if name and name == model else model


_installed = False


def install() -> None:
    """Wrap litellm.completion (idempotent). Call before the runner starts."""
    global _installed
    if _installed:
        return
    base = litellm.completion

    def completion(*args: Any, **kwargs: Any) -> Any:
        model = kwargs.get("model") or (args[0] if args else "")
        qualified = with_provider(model)
        if qualified != model:
            if "model" in kwargs or not args:
                kwargs["model"] = qualified
            else:
                args = (qualified, *args[1:])
            model = qualified
        for k, v in completion_kwargs(model).items():
            kwargs.setdefault(k, v)
        headers = trace.outbound_headers()
        if headers:
            kwargs["extra_headers"] = {**(kwargs.get("extra_headers") or {}), **headers}
        return base(*args, **kwargs)

    litellm.completion = completion
    _installed = True
