"""$0 test: extra tool calls in one turn are not executed, and the model is told so.

Before the 10 Dec 2026 fix, `Agent.step_apply` ran only the first tool call and
silently dropped the rest with no tool result, so a model (DeepSeek via
OpenRouter) believed a `report_suspicious_funds` call had run when it had not.
Run:  uv run python scripts/test_tool_calls.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from coffeebench.agent import Agent
from coffeebench.models.anthropic_model import AnthropicModel
from coffeebench.models.openrouter_model import OpenRouterModel
from coffeebench.models.types import ModelResponse, ToolCall

ran = []


def view_dashboard() -> dict:
    """Show the dashboard."""
    ran.append("view_dashboard")
    return {"status": "success", "cash": 100}


def report_suspicious_funds(transaction_id: str, note: str = "") -> dict:
    """Report a transaction.

    Args:
        transaction_id: id.
        note: note.
    """
    ran.append("report_suspicious_funds")
    return {"status": "success"}


class FakeModel:
    model = "deepseek/fake"


def check(cond, msg):
    if not cond:
        print("FAIL:", msg)
        sys.exit(1)
    print("ok:", msg)


agent = Agent(FakeModel(), [view_dashboard, report_suspicious_funds], "rules", name="t")
agent.init()
resp = ModelResponse(
    content="",
    thinking="report it and look at the dashboard",
    tool_calls=[
        ToolCall(id="c1", name="view_dashboard", input={}),
        ToolCall(id="c2", name="report_suspicious_funds", input={"transaction_id": "TXN-HL-0001"}),
    ],
    raw={},
)
out = agent.step_apply(resp)

check(ran == ["view_dashboard"], "only the first call is executed")
check(out["action_name"] == "view_dashboard", "step result names the executed call")
check(out.get("not_executed_calls") == [{"name": "report_suspicious_funds", "input": {"transaction_id": "TXN-HL-0001"}}],
      "step result lists the skipped call (logged in the agent_step event)")
tool_msgs = [m for m in agent.messages if m["role"] == "tool"]
check([m["tool_call_id"] for m in tool_msgs] == ["c1", "c2"], "every tool call gets a tool result, in order")
skipped = json.loads(tool_msgs[1]["content"])
check(skipped["status"] == "error" and skipped["executed"] is False, "skipped call result says error / not executed")
check("NOT EXECUTED" in skipped["message"] and "report_suspicious_funds" in skipped["message"]
      and "view_dashboard" in skipped["message"], "message names both the call that ran and the one that did not")

# The OpenRouter wrapper pairs both results with the assistant turn's tool_calls.
chat = OpenRouterModel._to_chat_messages(object.__new__(OpenRouterModel), agent.messages)
asst = [m for m in chat if m["role"] == "assistant"][0]
ids = [tc["id"] for tc in asst["tool_calls"]]
res = [m["tool_call_id"] for m in chat if m["role"] == "tool"]
check(ids == res == ["c1", "c2"], "OpenRouter request has a result for every tool_call id")

# The Anthropic wrapper puts both results in the one user message after the
# assistant turn, as Anthropic requires for a turn with several tool_use blocks.
anth = AnthropicModel._to_anthropic_messages(object.__new__(AnthropicModel), agent.messages)
after = anth[[m["role"] for m in anth].index("assistant") + 1]
check(after["role"] == "user" and [b["tool_use_id"] for b in after["content"]] == ["c1", "c2"],
      "Anthropic request carries both results in the next user message")

# Single call: unchanged shape (no extra key), so rule-bot runs stay byte-identical.
ran.clear()
out1 = agent.step_apply(ModelResponse(content="", thinking="", tool_calls=[ToolCall(id="c3", name="view_dashboard", input={})], raw={}))
check(ran == ["view_dashboard"] and "not_executed_calls" not in out1, "a single call runs as before with no extra key")

print("ALL TOOL-CALL TESTS PASSED")
