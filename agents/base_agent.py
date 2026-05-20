import anthropic
import json
from typing import Any
from config import get_settings
from utils import get_logger
from db.postgres import log_agent_event

logger = get_logger(__name__)
settings = get_settings()


class BaseAgent:
    name: str = "base_agent"
    model: str = None

    def __init__(self):
        self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        self.model = self.model or settings.agent_model

    def _run_with_tools(
        self,
        system: str,
        messages: list[dict],
        tools: list[dict],
        max_tokens: int = 4096,
    ) -> tuple[str, list[dict]]:
        tool_results_accumulated = []
        current_messages = list(messages)

        while True:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                tools=tools,
                messages=current_messages,
            )

            tool_uses = [b for b in response.content if b.type == "tool_use"]
            text_blocks = [b for b in response.content if b.type == "text"]

            if not tool_uses:
                final_text = " ".join(b.text for b in text_blocks)
                return final_text, tool_results_accumulated

            current_messages.append({"role": "assistant", "content": response.content})

            tool_result_content = []
            for tool_use in tool_uses:
                result = self._dispatch_tool(tool_use.name, tool_use.input)
                tool_results_accumulated.append({
                    "tool": tool_use.name,
                    "input": tool_use.input,
                    "output": result,
                })
                tool_result_content.append({
                    "type": "tool_result",
                    "tool_use_id": tool_use.id,
                    "content": json.dumps(result) if not isinstance(result, str) else result,
                })

            current_messages.append({"role": "user", "content": tool_result_content})

            if response.stop_reason == "end_turn":
                final_text = " ".join(b.text for b in text_blocks)
                return final_text, tool_results_accumulated

    def _dispatch_tool(self, tool_name: str, tool_input: dict) -> Any:
        raise NotImplementedError(f"{self.name} must implement _dispatch_tool")

    async def log_event(self, case_id: str, event_type: str, payload: dict) -> None:
        try:
            await log_agent_event(case_id, self.name, event_type, payload)
        except Exception as e:
            logger.warning("agent.log_failed", agent=self.name, error=str(e))
