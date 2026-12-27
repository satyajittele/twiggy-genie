"""Talks to any OpenAI-compatible chat API with streaming and tool calls.

Providers are tried in order, so one exhausted free quota does not take Genie down.
"""
import asyncio
import json
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx

from . import config


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str
    api_key: str = field(repr=False)  # never printed, not even in an error
    model: str
    # Paid list price in USD per million tokens. Used for the cost column of the evals.
    input_price: float
    output_price: float


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0

    def add(self, other: "Usage"):
        self.calls += other.calls
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cost_usd += other.cost_usd


@dataclass
class Completion:
    text: str
    tool_calls: list[dict]
    usage: Usage


class LlmError(Exception):
    pass


def _provider(name: str, base_url: str, model: str, input_price: float, output_price: float) -> Provider:
    """These are the defaults. The environment can replace each one, for example GEMINI_MODEL."""
    def setting(suffix: str, default):
        return os.environ.get(f"{name.upper()}_{suffix}") or default
    return Provider(
        name, setting("BASE_URL", base_url), setting("API_KEY", ""), setting("MODEL", model),
        float(setting("INPUT_PRICE", input_price)), float(setting("OUTPUT_PRICE", output_price)))


def configured_providers() -> list[Provider]:
    """Every provider that has a key, in the order in which they are tried."""
    if config.llm_mode() == "rules":
        return []
    providers = [
        _provider("gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-3.5-flash-lite", 0.3, 2.5),
        _provider("groq", "https://api.groq.com/openai/v1", "openai/gpt-oss-120b", 0.33, 0.71),
        _provider("openrouter", "https://openrouter.ai/api/v1", "", 0, 0),
    ]
    return [provider for provider in providers if provider.api_key and provider.model]


def _for_provider(provider: Provider, messages: list[dict]) -> list[dict]:
    """Gemini attaches a signature to tool calls (extra_content) and wants it back unchanged.
    Other providers may reject the unknown field."""
    if provider.name == "gemini":
        return messages
    return [
        {**message, "tool_calls": [{k: v for k, v in call.items() if k != "extra_content"}
                                   for call in message["tool_calls"]]}
        if message.get("tool_calls") else message
        for message in messages
    ]


async def complete(provider: Provider, messages: list[dict], tools: list[dict],
                   on_text: Callable[[str], None]) -> Completion:
    """One streamed completion from one provider. Raises when the request or the stream fails."""
    body = {
        "model": provider.model, "messages": _for_provider(provider, messages), "tools": tools, "temperature": 0.2,
        "stream": True, "stream_options": {"include_usage": True},
    }
    text = ""
    tool_calls: dict[int, dict] = {}
    usage = Usage(calls=1)
    async with (
        asyncio.timeout(config.LLM_TIMEOUT_SECONDS),
        httpx.AsyncClient(timeout=config.LLM_TIMEOUT_SECONDS) as client,
        client.stream("POST", f"{provider.base_url}/chat/completions", json=body,
                      headers={"Authorization": f"Bearer {provider.api_key}"}) as response,
    ):
        if response.status_code != 200:
            raise LlmError(f"{provider.name} {response.status_code}: {(await response.aread()).decode()[:300]}")
        async for line in response.aiter_lines():
            data = line.removeprefix("data:").strip()
            if not line.startswith("data:") or data == "[DONE]":
                continue
            chunk = json.loads(data)
            if chunk.get("usage"):
                usage.input_tokens = chunk["usage"].get("prompt_tokens") or 0
                usage.output_tokens = chunk["usage"].get("completion_tokens") or 0
            delta = (chunk.get("choices") or [{}])[0].get("delta") or {}
            if delta.get("content"):
                text += delta["content"]
                on_text(delta["content"])
            for part in delta.get("tool_calls") or []:
                _merge_tool_call(tool_calls, part)
    usage.cost_usd = (usage.input_tokens * provider.input_price + usage.output_tokens * provider.output_price) / 1e6
    return Completion(text, [tool_calls[index] for index in sorted(tool_calls)], usage)


def _merge_tool_call(tool_calls: dict[int, dict], part: dict):
    """The arguments of one call arrive in pieces that share an index."""
    index = part.get("index")
    if index is None:
        index = len(tool_calls)
    call = tool_calls.setdefault(index, {
        "id": f"call_{uuid.uuid4().hex[:8]}", "type": "function", "function": {"name": "", "arguments": ""}})
    function = part.get("function") or {}
    call["id"] = part.get("id") or call["id"]
    call["function"]["name"] = function.get("name") or call["function"]["name"]
    call["function"]["arguments"] += function.get("arguments") or ""
    if part.get("extra_content"):
        call["extra_content"] = part["extra_content"]
