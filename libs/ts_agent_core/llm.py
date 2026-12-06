"""LLM provider abstraction layer for TS-Office."""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from typing import Any

import httpx
from pydantic import BaseModel

from ts_agent_core.logging import AGENT_COST_SGD, AGENT_TOKENS

# Approximate SGD cost per 1M tokens (USD->SGD ~1.35)
_DEFAULT_PRICING_SGD_PER_1M: dict[str, tuple[float, float]] = {
    "claude-sonnet-4-6": (4.05, 20.25),
    "claude-haiku-4-5": (1.08, 5.40),
    "gpt-4o": (3.38, 13.50),
    "gpt-4o-mini": (0.20, 0.81),
    "mock": (0.0, 0.0),
}


def estimate_cost_sgd(model: str, input_tokens: int, output_tokens: int) -> float:
    """Estimate call cost in SGD based on model pricing table."""
    in_rate, out_rate = _DEFAULT_PRICING_SGD_PER_1M.get(model, (4.05, 20.25))
    return round((input_tokens / 1_000_000) * in_rate + (output_tokens / 1_000_000) * out_rate, 6)


def sanitise_british_output(text: str) -> str:
    """Ensure generated text never contains em dashes."""
    return text.replace("\u2014", ", ").replace(" — ", ", ")


class LLMResponse(BaseModel):
    """Normalised response returned by any LLM provider."""

    content: str
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_sgd: float = 0.0


class LLMProvider(ABC):
    """Abstract base class for LLM providers."""

    provider_name: str

    @abstractmethod
    async def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        model: str,
        max_tokens: int = 2048,
        temperature: float = 0.2,
    ) -> LLMResponse:
        """Generate a completion from the configured model."""


class AnthropicProvider(LLMProvider):
    """Anthropic Messages API provider."""

    provider_name = "anthropic"

    def __init__(self, api_key: str | None = None, base_url: str | None = None) -> None:
        self.api_key = api_key or os.getenv("ANTHROPIC_API_KEY", "")
        self.base_url = (
            base_url or os.getenv("LLM_BASE_URL") or "https://api.anthropic.com"
        ).rstrip("/")

    async def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        model: str,
        max_tokens: int = 2048,
        temperature: float = 0.2,
    ) -> LLMResponse:
        if not self.api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not configured")
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{self.base_url}/v1/messages",
                headers={
                    "x-api-key": self.api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": model,
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                    "system": system_prompt,
                    "messages": [{"role": "user", "content": user_prompt}],
                },
            )
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
        text_parts = [b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"]
        usage = data.get("usage", {})
        in_tok = int(usage.get("input_tokens", 0))
        out_tok = int(usage.get("output_tokens", 0))
        return LLMResponse(
            content=sanitise_british_output("".join(text_parts)),
            provider=self.provider_name,
            model=model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_sgd=estimate_cost_sgd(model, in_tok, out_tok),
        )


class OpenAICompatibleProvider(LLMProvider):
    """OpenAI Chat Completions provider (used by default for independent Governance Agent)."""

    provider_name = "openai"

    def __init__(self, api_key: str | None = None, base_url: str | None = None) -> None:
        self.api_key = api_key or os.getenv("GOVERNANCE_API_KEY") or os.getenv("OPENAI_API_KEY", "")
        self.base_url = (base_url or "https://api.openai.com/v1").rstrip("/")

    async def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        model: str,
        max_tokens: int = 2048,
        temperature: float = 0.2,
    ) -> LLMResponse:
        if not self.api_key:
            raise RuntimeError("OPENAI_API_KEY / GOVERNANCE_API_KEY is not configured")
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
            )
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
        content = data["choices"][0]["message"]["content"]
        usage = data.get("usage", {})
        in_tok = int(usage.get("prompt_tokens", 0))
        out_tok = int(usage.get("completion_tokens", 0))
        return LLMResponse(
            content=sanitise_british_output(str(content)),
            provider=self.provider_name,
            model=model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_sgd=estimate_cost_sgd(model, in_tok, out_tok),
        )


class MockLLMProvider(LLMProvider):
    """Deterministic mock provider for offline development and automated tests."""

    provider_name = "mock"

    def __init__(self, fixed_response: str = '{"status": "ok"}') -> None:
        self.fixed_response = fixed_response
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        model: str,
        max_tokens: int = 2048,
        temperature: float = 0.2,
    ) -> LLMResponse:
        self.calls.append(
            {"system_prompt": system_prompt, "user_prompt": user_prompt, "model": model}
        )
        in_tok = max(1, len(system_prompt + user_prompt) // 4)
        out_tok = max(1, len(self.fixed_response) // 4)
        return LLMResponse(
            content=sanitise_british_output(self.fixed_response),
            provider=self.provider_name,
            model=model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_sgd=0.0,
        )


class LLMClient:
    """Facade wrapping a configured LLMProvider and recording metrics."""

    def __init__(
        self,
        *,
        agent_id: str,
        provider: LLMProvider,
        model: str,
    ) -> None:
        self.agent_id = agent_id
        self.provider = provider
        self.model = model

    @classmethod
    def from_config(
        cls,
        *,
        agent_id: str,
        provider_name: str,
        model: str,
        api_key: str | None = None,
        base_url: str | None = None,
    ) -> LLMClient:
        name = provider_name.lower()
        if name == "anthropic":
            provider: LLMProvider = AnthropicProvider(api_key=api_key, base_url=base_url)
        elif name == "openai":
            provider = OpenAICompatibleProvider(api_key=api_key, base_url=base_url)
        elif name == "mock":
            provider = MockLLMProvider()
        else:
            raise ValueError(f"Unsupported LLM provider: {provider_name}")
        return cls(agent_id=agent_id, provider=provider, model=model)

    async def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 2048,
        temperature: float = 0.2,
    ) -> LLMResponse:
        resp = await self.provider.complete(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            model=self.model,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        AGENT_TOKENS.labels(
            agent_id=self.agent_id,
            provider=resp.provider,
            model=resp.model,
            direction="input",
        ).inc(resp.input_tokens)
        AGENT_TOKENS.labels(
            agent_id=self.agent_id,
            provider=resp.provider,
            model=resp.model,
            direction="output",
        ).inc(resp.output_tokens)
        AGENT_COST_SGD.labels(
            agent_id=self.agent_id,
            provider=resp.provider,
            model=resp.model,
        ).inc(resp.cost_sgd)
        return resp
