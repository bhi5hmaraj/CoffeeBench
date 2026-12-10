"""OpenRouter (openrouter.ai): an OpenAI-compatible endpoint.

Model strings are OpenRouter slugs `<org>/<model>`, optionally pinned to one
upstream with `@<provider>` (e.g. `z-ai/glm-5.2@z-ai`); otherwise the
official provider in OFFICIAL_PROVIDER is pinned with fallbacks disabled, so
OpenRouter never routes to a cheaper third-party host.
"""

from coffeebench.models.chat_completions import ChatCompletionsModel, Endpoint

OFFICIAL_PROVIDER = {
    "moonshotai/kimi-k2.6": "moonshotai",
    "z-ai/glm-5.1": "z-ai",
    "z-ai/glm-5.2": "z-ai",
    "z-ai/glm-5.3-flash": "z-ai",
    "openai/gpt-5.5": "openai",
    "qwen/qwen3.7-max": "alibaba",
    "minimax/minimax-m3": "minimax",
}

# USD per 1M tokens at each model's official provider; cached_input is the
# input_cache_read rate. Snapshotted 2026-06-30 unless noted.
PRICING = {
    "moonshotai/kimi-k2.6": {"input": 0.95, "cached_input": 0.16, "output": 4.00},
    "z-ai/glm-5.1": {"input": 1.40, "cached_input": 0.26, "output": 4.40},
    "z-ai/glm-5.2": {"input": 1.40, "cached_input": 0.26, "output": 4.40},
    # Z.AI (official) endpoint rate on OpenRouter, 2026-12-10.
    "z-ai/glm-5.3-flash": {"input": 0.15, "cached_input": 0.03, "output": 0.50},
    # Official OpenAI (standard tier) rate for gpt-5.5 on OpenRouter.
    "openai/gpt-5.5": {"input": 5.00, "cached_input": 0.50, "output": 30.00},
    # Neutral background candidates (non-overlapping families) for the
    # family-confound ablation.
    "qwen/qwen3.7-max": {"input": 1.475, "cached_input": 0.295, "output": 4.425},
    "minimax/minimax-m3": {"input": 0.30, "cached_input": 0.06, "output": 1.20},
    # Non-US Raj comparison model (OpenRouter listing, 2026-12-09).
    "deepseek/deepseek-v4-pro-0813": {"input": 0.1294, "cached_input": 0.13, "output": 4.40},
}

OPENROUTER = Endpoint(
    name="openrouter",
    base_url="https://openrouter.ai/api/v1",
    api_key_env="OPENROUTER_API_KEY",
    pricing=PRICING,
    official_provider=OFFICIAL_PROVIDER,
    reasoning_control="openrouter",
)


class OpenRouterModel(ChatCompletionsModel):
    OFFICIAL_PROVIDER = OFFICIAL_PROVIDER

    def __init__(self, model: str = "moonshotai/kimi-k2.6", effort: str | None = None, provider: str | None = None):
        super().__init__(OPENROUTER, model=model, effort=effort, provider=provider)


if __name__ == "__main__":
    m = OpenRouterModel()
    print(m.query([{"role": "user", "content": "Hello!"}]).content)
