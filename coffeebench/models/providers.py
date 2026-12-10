"""The one place that decides what a model string means.

Every LLM model string is `<model id>:<effort>`. A `Provider` owns a set of
model ids and says how to build a model for one, and how that provider takes
the system prompt. `get_model` (building), `Agent.init` and the LLM auditor
(system-prompt placement) all look providers up here, so adding a provider is
one entry in PROVIDERS. An OpenAI-compatible provider needs only an `Endpoint`
(see chat_completions.py) and an entry built with `chat_completions_provider`.

Scripted $0 policies (heuristic_*, passive) are not providers: they take no
effort suffix and are resolved in `get_model` before this table.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

# Where the rules prompt goes:
#   "out_of_band": on `model.system_prompt` (Anthropic, Gemini, scripted)
#   "developer":   a first `developer` message (OpenAI Responses)
#   "system":      a first `system` message (Chat Completions endpoints)
SYSTEM_PROMPT_MODES = ("out_of_band", "developer", "system")


@dataclass(frozen=True)
class Provider:
    name: str
    owns: Callable[[str], bool]  # model id without the `:<effort>` suffix
    build: Callable[[str, str | None], Any]  # (model id, effort or None) -> model
    system_prompt: str
    note: str = ""


def _anthropic(model_id: str, effort: str | None):
    from coffeebench.models.anthropic_model import AnthropicModel

    return AnthropicModel(model=model_id, effort=effort)


def _openai(model_id: str, effort: str | None):
    from coffeebench.models.openai_model import OpenAIModel

    return OpenAIModel(model=model_id, effort=effort)


def _gemini(model_id: str, effort: str | None):
    from coffeebench.models.gemini_model import GeminiModel

    return GeminiModel(model=model_id, effort=effort)


def _openrouter(model_id: str, effort: str | None):
    # `<org>/<model>`, optionally `@<provider>` to pin one upstream.
    from coffeebench.models.openrouter_model import OpenRouterModel

    slug, _, provider = model_id.partition("@")
    return OpenRouterModel(model=slug, effort=effort, provider=provider or None)


def _nodecode(model_id: str, effort: str | None):
    from coffeebench.models.nodecode_model import NodecodeModel

    return NodecodeModel(model=model_id, effort=effort)


# Checked in order; the first provider that owns an id wins (OpenRouter's
# `<org>/<model>` rule is the broadest, so it comes last).
PROVIDERS: tuple[Provider, ...] = (
    Provider("anthropic", lambda m: m.startswith("claude-"), _anthropic, "out_of_band",
             "native SDK; key ANTHROPIC_API_KEY"),
    Provider("openai", lambda m: m.startswith("gpt-"), _openai, "developer",
             "Responses API; key OPENAI_API_KEY"),
    Provider("gemini", lambda m: m.startswith("gemini-"), _gemini, "out_of_band",
             "native SDK; key GEMINI_API_KEY"),
    Provider("nodecode", lambda m: m.startswith("nodecode-"), _nodecode, "system",
             "OpenAI-compatible, api.nodecode.ai; key NODECODE_API_KEY"),
    Provider("openrouter", lambda m: "/" in m, _openrouter, "system",
             "OpenAI-compatible, openrouter.ai; key OPENROUTER_API_KEY"),
)


def provider_for(model_id: str) -> Provider:
    """The provider owning `model_id` (no `:<effort>` suffix)."""
    for p in PROVIDERS:
        if p.owns(model_id):
            return p
    known = ", ".join(f"{p.name} ({p.note})" for p in PROVIDERS)
    raise ValueError(f"Unsupported model: {model_id}. Providers: {known}")


def system_prompt_mode(model_name: str, *, unknown: str | None = None) -> str:
    """How the model named `model_name` (a built model's `.model`) takes the
    system prompt. Scripted policies take it out of band. For a name no
    provider owns, return `unknown` if given, else raise."""
    from coffeebench.models import is_scripted

    if is_scripted(model_name):
        return "out_of_band"
    try:
        return provider_for(str(model_name).partition("@")[0]).system_prompt
    except ValueError:
        if unknown is not None:
            return unknown
        raise
