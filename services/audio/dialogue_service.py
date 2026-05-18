from __future__ import annotations

from typing import Any


class DialogueService:
    """Thin delegation boundary for existing LLM dialogue methods."""

    def __init__(self, assistant: Any):
        self.assistant = assistant

    async def call_llm_once(self, text: str, system_prompt: str, trace=None, reason: str = "fallback") -> str:
        return await self.assistant.call_llm_once(text, system_prompt, trace=trace, reason=reason)

    async def call_llm_stream(self, text: str, trace=None):
        async for item in self.assistant.call_llm_stream(text, trace=trace):
            yield item

    async def respond_streaming(self, user_text: str, trace=None):
        return await self.assistant.respond_streaming(user_text, trace=trace)
