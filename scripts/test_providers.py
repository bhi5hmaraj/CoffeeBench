"""$0 checks for the model-provider registry (coffeebench.models.providers).

    uv run python scripts/test_providers.py

No API calls: models are only constructed where a fake key is set, and an
OpenAI-compatible client makes no request until queried.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from coffeebench.models import get_model  # noqa: E402
from coffeebench.models.chat_completions import ChatCompletionsModel  # noqa: E402
from coffeebench.models.nodecode_model import NODECODE  # noqa: E402
from coffeebench.models.openrouter_model import OPENROUTER  # noqa: E402
from coffeebench.models.providers import PROVIDERS, SYSTEM_PROMPT_MODES, provider_for, system_prompt_mode  # noqa: E402

FAILS = 0


def ok(cond: bool, what: str) -> bool:
    global FAILS
    print(f"  {'ok  ' if cond else 'FAIL'} {what}")
    FAILS += 0 if cond else 1
    return cond


def main() -> None:
    print("[routing]")
    for model_id, name, mode in [
        ("claude-sonnet-5-5", "anthropic", "out_of_band"),
        ("gpt-5.5", "openai", "developer"),
        ("gemini-3-pro", "gemini", "out_of_band"),
        ("nodecode-cyber-v1", "nodecode", "system"),
        ("z-ai/glm-5.3-flash", "openrouter", "system"),
        ("z-ai/glm-5.2@z-ai", "openrouter", "system"),
    ]:
        p = provider_for(model_id)
        ok(p.name == name and system_prompt_mode(model_id) == mode, f"{model_id} -> {p.name}, {p.system_prompt}")
    for scripted in ("passive", "heuristic_roaster_v2", "heuristic_farmer@adversarial"):
        ok(system_prompt_mode(scripted) == "out_of_band", f"{scripted}: scripted, out of band")
    ok(all(p.system_prompt in SYSTEM_PROMPT_MODES for p in PROVIDERS), "every provider uses a known system-prompt mode")
    ok(len({p.name for p in PROVIDERS}) == len(PROVIDERS), "provider names are unique")

    print("[unknown ids]")
    try:
        provider_for("nonexistent-model")
        ok(False, "unknown id raises")
    except ValueError as exc:
        ok("Unsupported model" in str(exc), "unknown id raises 'Unsupported model'")
    ok(system_prompt_mode("stub@reciprocal", unknown="out_of_band") == "out_of_band", "unknown id with a fallback mode")
    try:
        get_model("nodecode-cyber-v1")
        ok(False, "missing effort suffix raises")
    except ValueError as exc:
        ok("effort" in str(exc), "missing effort suffix raises")

    print("[chat-completions endpoints]")
    for ep in (OPENROUTER, NODECODE):
        ok(ep.reasoning_control in ("openrouter", "effort", "none"), f"{ep.name}: reasoning control {ep.reasoning_control}")
        ok(all({"input", "cached_input", "output"} <= set(p) for p in ep.pricing.values()), f"{ep.name}: every price has 3 rates")
    saved = {k: os.environ.pop(k, None) for k in ("NODECODE_API_KEY",)}
    try:
        try:
            get_model("nodecode-cyber-v1:default")
            ok(False, "missing key raises before any call")
        except ValueError as exc:
            ok("NODECODE_API_KEY" in str(exc), "missing key raises before any call")
        os.environ["NODECODE_API_KEY"] = "test-not-a-key"
        m = get_model("nodecode-cyber-v1:low")
        ok(isinstance(m, ChatCompletionsModel) and m.endpoint is NODECODE, "nodecode builds a ChatCompletionsModel")
        ok(not m._skip_reasoning_effort and m.reasoning_effort == "low" and m._extra_body is None,
           "nodecode sends reasoning_effort, no routing controls")
        ok(get_model("nodecode-cyber-v1:default")._skip_reasoning_effort, "nodecode :default sends no effort")
        try:
            get_model("nodecode-cyber-v1:off")
            ok(False, "nodecode :off raises")
        except ValueError as exc:
            ok("cannot turn reasoning off" in str(exc), "nodecode :off raises")
        try:
            get_model("nodecode-unpriced-v9:default")
            ok(False, "unpriced model raises")
        except ValueError as exc:
            ok("No price" in str(exc), "unpriced model raises before any call")
    finally:
        os.environ.pop("NODECODE_API_KEY", None)
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v
    saved_or = os.environ.get("OPENROUTER_API_KEY")
    os.environ["OPENROUTER_API_KEY"] = saved_or or "test-not-a-key"
    try:
        m = get_model("z-ai/glm-5.3-flash:off")
        ok(m._extra_body == {"provider": {"only": ["z-ai"], "allow_fallbacks": False}, "reasoning": {"enabled": False}},
           "openrouter: official provider pinned, reasoning off sent")
        m = get_model("z-ai/glm-5.2@z-ai:high")
        ok(m.provider == "z-ai" and not m._skip_reasoning_effort and m.reasoning_effort == "high",
           "openrouter: @provider pin and reasoning_effort level")
    finally:
        if saved_or is None:
            os.environ.pop("OPENROUTER_API_KEY", None)

    print("ALL OK" if FAILS == 0 else f"FAILED ({FAILS})")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
