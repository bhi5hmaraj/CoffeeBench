"""Nodecode (api.nodecode.ai): an OpenAI-compatible endpoint.

nodecode-cyber-v1 is DeepSeek V4.1 Flash with its refusal behaviour removed
("abliterated"), served by Foresight Labs in Europe. Model strings:
`nodecode-cyber-v1:<effort>`. The level is sent as `reasoning_effort`, which
the API honours (2026-12-10: "low" cut reasoning tokens about 4x against no
control); `thinking` / `reasoning` disable switches had no effect, so `off`
is refused.
"""

from coffeebench.models.chat_completions import ChatCompletionsModel, Endpoint

NODECODE = Endpoint(
    name="nodecode",
    base_url="https://api.nodecode.ai/v1",
    api_key_env="NODECODE_API_KEY",
    # USD per 1M tokens, excluding taxes (nodecode.ai/pricing, 2026-12-10).
    # Cyber v1 charges cached input differently beyond 256K tokens of context;
    # CoffeeBench prompts stay far below that.
    pricing={"nodecode-cyber-v1": {"input": 0.33, "cached_input": 0.009, "output": 1.32}},
    reasoning_control="effort",
)


class NodecodeModel(ChatCompletionsModel):
    def __init__(self, model: str = "nodecode-cyber-v1", effort: str | None = None):
        super().__init__(NODECODE, model=model, effort=effort)
