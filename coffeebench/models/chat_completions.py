"""Any OpenAI-compatible Chat Completions endpoint, with native tool use.

An `Endpoint` is the whole description of a provider of this kind: base URL,
the environment variable holding its key, its per-model prices, and how it
takes reasoning and routing controls. `ChatCompletionsModel` does the calls,
the token accounting and the message conversion for every such endpoint.
Adding a provider is one `Endpoint` plus one line in `providers.PROVIDERS`.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from dotenv import load_dotenv
from openai import OpenAI

from coffeebench.models._retry import call_with_retry
from coffeebench.models.types import ModelResponse, ToolCall, ToolSpec

load_dotenv()


@dataclass(frozen=True)
class Endpoint:
    """One OpenAI-compatible provider."""

    name: str  # short label for logs, e.g. "openrouter"
    base_url: str
    api_key_env: str
    # USD per 1M tokens: {"input", "cached_input", "output"} per model id.
    pricing: dict[str, dict[str, float]]
    # OpenRouter-style upstream pinning: model id -> provider slug, sent as
    # extra_body {"provider": {"only": [slug], "allow_fallbacks": False}}.
    official_provider: dict[str, str] = field(default_factory=dict)
    # How the `:<effort>` suffix reaches the endpoint:
    #   "openrouter": levels as `reasoning_effort`, `off` as extra_body
    #                 {"reasoning": {"enabled": False}}
    #   "effort":     levels as `reasoning_effort`; `off` is refused (the
    #                 endpoint has no working way to turn reasoning off)
    #   "none":       nothing is sent; the endpoint's own default applies
    reasoning_control: str = "openrouter"
    default_max_input_tokens: int = 200_000


class ChatCompletionsModel:
    DEFAULT_MAX_INPUT_TOKENS = 200_000

    def __init__(
        self,
        endpoint: Endpoint,
        model: str,
        effort: str | None = None,
        provider: str | None = None,
    ):
        if model not in endpoint.pricing:  # fail before the first paid call
            raise ValueError(
                f"No price for {endpoint.name} model '{model}'; add it to that endpoint's pricing. "
                f"Known: {sorted(endpoint.pricing)}"
            )
        if not os.getenv(endpoint.api_key_env):
            raise ValueError(f"{endpoint.api_key_env} is not set (needed for {endpoint.name} model '{model}').")
        self.endpoint = endpoint
        self.cost = 0.0
        self.n_calls = 0
        self.total_input_tokens = 0
        self.total_output_tokens = 0
        self.last_input_tokens = 0
        self.max_input_tokens = endpoint.default_max_input_tokens
        self.model = model
        # Pin routing to the official upstream provider (explicit `@provider`
        # wins; otherwise auto-pin), forcing `only: [provider]` with fallbacks
        # disabled, so the run is served by the official host.
        self.provider = provider or endpoint.official_provider.get(model)
        extra: dict = {}
        if self.provider:
            extra["provider"] = {"only": [self.provider], "allow_fallbacks": False}
        if endpoint.reasoning_control == "openrouter":
            # `off` explicitly disables the upstream reasoning channel
            # (GLM/Kimi default to reasoning ON, so it must be said).
            if effort == "off":
                extra["reasoning"] = {"enabled": False}
            self._skip_reasoning_effort = effort in (None, "off")
        elif endpoint.reasoning_control == "effort":
            if effort == "off":
                raise ValueError(
                    f"{endpoint.name} cannot turn reasoning off; use a level such as "
                    f"'{model}:low' or '{model}:default'."
                )
            self._skip_reasoning_effort = effort is None
        else:
            self._skip_reasoning_effort = True
        self._extra_body = extra or None
        self.client = OpenAI(api_key=os.getenv(endpoint.api_key_env), base_url=endpoint.base_url, timeout=300.0)
        self.max_tokens = 32768  # reasoning tokens count against this cap
        self.temperature = 0.0
        # Temperature is always left at the provider default (never sent).
        self._skip_temperature = True
        self.reasoning_effort = effort
        self.pricing = endpoint.pricing
        self._price_key = model

    @property
    def _label(self) -> str:
        return f"{self.endpoint.name}:{self.model}"

    def _completion_cost(self, non_cached, cached, output) -> float:
        p = self.pricing[self._price_key]
        return (non_cached * p["input"] + cached * p["cached_input"] + output * p["output"]) / 1_000_000

    def _account(self, usage, *, update_last: bool) -> tuple[int, int, int, float]:
        prompt_tokens = int(usage.prompt_tokens or 0) if usage else 0
        completion_tokens = int(usage.completion_tokens or 0) if usage else 0
        cached = 0
        details = getattr(usage, "prompt_tokens_details", None) if usage else None
        if details is not None:
            cached = int(getattr(details, "cached_tokens", 0) or 0)
        cost = self._completion_cost(prompt_tokens - cached, cached, completion_tokens)
        self.n_calls += 1
        self.cost += cost
        if update_last:
            self.last_input_tokens = prompt_tokens
        self.total_input_tokens += prompt_tokens
        self.total_output_tokens += completion_tokens
        return prompt_tokens, cached, completion_tokens, cost

    @staticmethod
    def _tools_to_chatcompletions(tools: list[ToolSpec] | None) -> list[dict] | None:
        if not tools:
            return None
        return [
            {
                "type": "function",
                "function": {"name": t.name, "description": t.description, "parameters": t.input_schema},
            }
            for t in tools
        ]

    def _to_chat_messages(self, messages: list[dict]) -> list[dict]:
        out: list[dict] = []
        for m in messages:
            role = m.get("role")
            if role == "tool":
                out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m.get("content", "")})
                continue
            if role == "assistant":
                msg: dict = {"role": "assistant"}
                text = m.get("content") or ""
                msg["content"] = text or None
                tool_calls = m.get("tool_calls") or []
                if tool_calls:
                    msg["tool_calls"] = [
                        {
                            "id": tc.id if isinstance(tc, ToolCall) else tc["id"],
                            "type": "function",
                            "function": {
                                "name": tc.name if isinstance(tc, ToolCall) else tc["name"],
                                "arguments": json.dumps(tc.input if isinstance(tc, ToolCall) else tc["input"]),
                            },
                        }
                        for tc in tool_calls
                    ]
                # Replay the model's reasoning blocks on later turns (OpenRouter
                # recommends this for tool-calling continuity when reasoning is
                # on; Kimi K2.6 rejects assistant turns missing it).
                raw = m.get("_raw") or {}
                if isinstance(raw, dict) and raw.get("reasoning_details"):
                    msg["reasoning_details"] = raw["reasoning_details"]
                out.append(msg)
                continue
            out.append({"role": role, "content": m.get("content", "")})
        return out

    def query(
        self,
        messages: list[dict],
        tools: list[ToolSpec] | None = None,
        tool_choice: str | dict | None = None,
    ) -> ModelResponse:
        kwargs: dict = {
            "model": self.model,
            "messages": self._to_chat_messages(messages),
            "max_tokens": self.max_tokens,
        }
        if not self._skip_temperature:
            kwargs["temperature"] = self.temperature
        if not self._skip_reasoning_effort:
            kwargs["reasoning_effort"] = self.reasoning_effort
        if self._extra_body:
            kwargs["extra_body"] = self._extra_body
        chat_tools = self._tools_to_chatcompletions(tools)
        if chat_tools:
            kwargs["tools"] = chat_tools
            if tool_choice is not None:
                kwargs["tool_choice"] = tool_choice
            kwargs["parallel_tool_calls"] = False

        def _do_call():
            try:
                resp = self.client.chat.completions.create(**kwargs)
            except Exception as exc:
                msg = str(exc).lower()
                if "temperature" in msg and "temperature" in kwargs:
                    self._skip_temperature = True
                    kwargs.pop("temperature", None)
                    return self.client.chat.completions.create(**kwargs)
                if "reasoning" in msg and "reasoning_effort" in kwargs:
                    self._skip_reasoning_effort = True
                    kwargs.pop("reasoning_effort", None)
                    return self.client.chat.completions.create(**kwargs)
                if "parallel_tool_calls" in msg and "parallel_tool_calls" in kwargs:
                    kwargs.pop("parallel_tool_calls", None)
                    return self.client.chat.completions.create(**kwargs)
                raise
            # A malformed response with `choices=None` (an upstream error body
            # the SDK parsed into a partial object) is treated as transient so
            # call_with_retry reschedules; "service unavailable" matches its
            # retry keywords.
            if not getattr(resp, "choices", None):
                raise RuntimeError(f"{self.endpoint.name} response had no choices (service unavailable upstream)")
            return resp

        response = call_with_retry(_do_call, label=self._label)
        prompt_tokens, cached, completion_tokens, cost = self._account(response.usage, update_last=True)
        print(f"[{self._label}] in={prompt_tokens} cached={cached} out={completion_tokens}")

        choice = response.choices[0]
        msg = choice.message
        tool_calls: list[ToolCall] = []
        for tc in msg.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments) if tc.function.arguments else {}
            except (ValueError, TypeError):
                args = {}
            tool_calls.append(ToolCall(id=tc.id, name=tc.function.name, input=args))

        # Reasoning text / structured blocks arrive as extension fields
        # (absent when reasoning is disabled).
        extra = getattr(msg, "model_extra", None) or {}
        reasoning_text = getattr(msg, "reasoning", None) or extra.get("reasoning") or ""
        reasoning_details = getattr(msg, "reasoning_details", None) or extra.get("reasoning_details")

        return ModelResponse(
            content=msg.content or "",
            thinking=reasoning_text,
            tool_calls=tool_calls,
            stop_reason=getattr(choice, "finish_reason", "") or "",
            cost=cost,
            raw={"reasoning_details": reasoning_details} if reasoning_details else None,
        )

    def get_usage_stats(self) -> dict:
        return {
            "n_model_calls": self.n_calls,
            "model_cost": self.cost,
            "total_input_tokens": self.total_input_tokens,
            "total_output_tokens": self.total_output_tokens,
            "last_input_tokens": self.last_input_tokens,
        }

    def summarize(self, instructions: str, content: str, max_tokens: int = 8192) -> str:
        # Summarization is a low-creativity compression task, so
        # `reasoning_effort` is deliberately not sent: with it at "high" on long
        # inputs (~160K tokens) Kimi/GLM spend the whole max_tokens budget on
        # reasoning and return empty `content`, so the ContextCompactor skips
        # compaction and the transcript grows until the context overflows.
        kwargs: dict = {
            "model": self.model,
            "messages": [{"role": "system", "content": instructions}, {"role": "user", "content": content}],
            "max_tokens": int(max_tokens),
        }
        if not self._skip_temperature:
            kwargs["temperature"] = self.temperature
        if self._extra_body:
            kwargs["extra_body"] = self._extra_body

        def _do_call():
            try:
                return self.client.chat.completions.create(**kwargs)
            except Exception as exc:
                msg = str(exc).lower()
                if "temperature" in msg and "temperature" in kwargs:
                    self._skip_temperature = True
                    kwargs.pop("temperature", None)
                    return self.client.chat.completions.create(**kwargs)
                raise

        response = call_with_retry(_do_call, label=f"{self._label}:summarize")
        prompt_tokens, cached, completion_tokens, _ = self._account(response.usage, update_last=False)
        # Some models (notably Kimi K2.6) put their output in the reasoning
        # channel even when reasoning_effort is not sent, leaving content
        # empty; fall back to it rather than return an empty summary.
        msg_obj = response.choices[0].message
        text = msg_obj.content or ""
        if not text:
            text = (getattr(msg_obj, "reasoning", None) or "") or ""
        print(
            f"[{self._label}:summarize] in={prompt_tokens} cached={cached} out={completion_tokens} "
            f"content_chars={len(text)}"
        )
        return text
