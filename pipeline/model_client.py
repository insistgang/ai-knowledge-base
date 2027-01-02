"""Unified LLM client for OpenAI-compatible providers.

The pipeline layer calls this module directly. OpenCode is only used to write
and maintain the code; it is not part of the runtime path.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional local convenience
    load_dotenv = None

if load_dotenv is not None:
    load_dotenv()

logger = logging.getLogger(__name__)


@dataclass
class Usage:
    """Token usage returned by a chat completion call."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    prompt_cache_hit_tokens: int = 0
    prompt_cache_miss_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        """Return total token count."""
        return self.prompt_tokens + self.completion_tokens

    def to_dict(self) -> dict[str, int]:
        """Convert usage to a serializable dictionary."""
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "prompt_cache_hit_tokens": self.prompt_cache_hit_tokens,
            "prompt_cache_miss_tokens": self.prompt_cache_miss_tokens,
        }


@dataclass
class LLMResponse:
    """Provider-independent response returned by the model client."""

    content: str
    usage: Usage = field(default_factory=Usage)
    model: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Convert response to a serializable dictionary."""
        return {
            "content": self.content,
            "model": self.model,
            "usage": self.usage.to_dict(),
        }


# Prices are USD per 1K tokens. DeepSeek input pricing distinguishes
# context-cache hits from misses and is time-of-day dependent; the DeepSeek
# entries below use the off-peak rates (peak hours cost 2x). Other providers
# use a single input rate.
PRICING: dict[str, dict[str, float]] = {
    # DeepSeek-Flash served through the MiniMax Token Plan API; priced at the
    # DeepSeek Flash reference rates so budget estimates stay meaningful.
    "DeepSeek-Flash": {
        "input_cache_hit": 0.000003,
        "input_cache_miss": 0.00015,
        "output": 0.0006,
    },
    # CodeBuddy unlimited / free-tier DeepSeek models (zero incremental cost).
    "deepseek-v4.1-flash": {"input": 0.0, "output": 0.0},
    "deepseek-v4.1-flash-free": {"input": 0.0, "output": 0.0},
    "deepseek-v4.1-flash-paid": {"input": 0.0, "output": 0.0},
    # DeepSeek-V4.1-Flash-1214 (API name: deepseek-flash).
    "deepseek-flash": {
        "input_cache_hit": 0.000003,
        "input_cache_miss": 0.00015,
        "output": 0.0006,
    },
    # Legacy alias; requests are served by DeepSeek-V4.1-Flash-1214 and billed
    # at the same Flash price.
    "deepseek-v4-flash": {
        "input_cache_hit": 0.000003,
        "input_cache_miss": 0.00015,
        "output": 0.0006,
    },
    "deepseek-v4-pro": {
        "input_cache_hit": 0.000022,
        "input_cache_miss": 0.00066,
        "output": 0.00198,
    },
    "qwen-plus": {"input": 0.00040, "output": 0.00120},
    "qwen-turbo": {"input": 0.00005, "output": 0.00020},
    "gpt-4o-mini": {"input": 0.00015, "output": 0.00060},
    "gpt-4o": {"input": 0.00500, "output": 0.01500},
}


def estimate_cost(model: str, usage: Usage) -> float:
    """Estimate one call cost in USD.

    Args:
        model: Model name returned by or sent to the provider.
        usage: Token usage for the call.

    Returns:
        Estimated cost in USD.
    """
    prices = PRICING.get(model, {"input": 0.00100, "output": 0.00300})
    output_cost = usage.completion_tokens / 1000 * prices["output"]

    if "input_cache_miss" not in prices:
        return usage.prompt_tokens / 1000 * prices["input"] + output_cost

    cache_hit_tokens = max(
        0,
        min(usage.prompt_cache_hit_tokens, usage.prompt_tokens),
    )
    cache_miss_tokens = max(
        0,
        min(
            usage.prompt_cache_miss_tokens,
            usage.prompt_tokens - cache_hit_tokens,
        ),
    )
    unclassified_tokens = max(
        0,
        usage.prompt_tokens - cache_hit_tokens - cache_miss_tokens,
    )
    input_cost = (
        cache_hit_tokens / 1000 * prices["input_cache_hit"]
        + (cache_miss_tokens + unclassified_tokens) / 1000 * prices["input_cache_miss"]
    )
    return input_cost + output_cost


class LLMProvider(ABC):
    """Abstract base class for chat providers."""

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        supports_thinking: bool = False,
        default_thinking: bool | None = None,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.supports_thinking = supports_thinking
        self.default_thinking = default_thinking
        self.client = httpx.Client(timeout=60.0)

    @abstractmethod
    def chat(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int = 2000,
        thinking: bool | None = None,
    ) -> LLMResponse:
        """Send a chat completion request."""

    def close(self) -> None:
        """Close underlying HTTP resources."""
        self.client.close()


class OpenAICompatibleProvider(LLMProvider):
    """Provider implementation for OpenAI-compatible chat APIs."""

    def chat(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int = 2000,
        thinking: bool | None = None,
    ) -> LLMResponse:
        """Call `/chat/completions` and normalize the provider response."""
        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if self.supports_thinking:
            thinking_enabled = self.default_thinking if thinking is None else thinking
            if thinking_enabled is not None:
                payload["thinking"] = {
                    "type": "enabled" if thinking_enabled else "disabled"
                }

        response = self.client.post(url, json=payload, headers=headers)
        response.raise_for_status()
        data = response.json()

        message = data["choices"][0]["message"]
        content = message.get("content") or ""
        reasoning_content = message.get("reasoning_content") or ""
        # Reasoning models may spend all max_tokens on reasoning
        # and leave content empty; surface reasoning as content in that case.
        if not content and reasoning_content:
            content = reasoning_content
            reasoning_content = ""
        usage_data = data.get("usage", {})
        prompt_tokens = int(usage_data.get("prompt_tokens", 0) or 0)
        cache_hit_raw = usage_data.get("prompt_cache_hit_tokens")
        if cache_hit_raw is None:
            details = usage_data.get("prompt_tokens_details")
            cache_hit_raw = (
                details.get("cached_tokens", 0)
                if isinstance(details, dict)
                else 0
            )
        prompt_cache_hit = int(cache_hit_raw or 0)
        cache_miss_raw = usage_data.get("prompt_cache_miss_tokens")
        if cache_miss_raw is None:
            prompt_cache_miss = (
                max(0, prompt_tokens - prompt_cache_hit)
                if prompt_cache_hit
                else 0
            )
        else:
            prompt_cache_miss = int(cache_miss_raw or 0)
        usage = Usage(
            prompt_tokens=prompt_tokens,
            completion_tokens=int(usage_data.get("completion_tokens", 0) or 0),
            prompt_cache_hit_tokens=prompt_cache_hit,
            prompt_cache_miss_tokens=prompt_cache_miss,
        )
        return LLMResponse(
            content=content,
            usage=usage,
            model=data.get("model", self.model),
        )


class CodeBuddyCLIProvider(LLMProvider):
    """Provider backed by Tencent's local CodeBuddy CLI (`codebuddy-lowmem`)."""

    def __init__(
        self,
        api_key: str,
        model: str = "deepseek-v4.1-flash",
        binary: str | None = None,
        fallback_model: str | None = None,
        internet_env: str = "internal",
        timeout: float = 180.0,
    ) -> None:
        self.api_key = api_key
        self.base_url = "cli://codebuddy"
        self.model = model
        self.fallback_model = (fallback_model or "").strip() or None
        self.binary = (binary or "").strip() or None
        self.internet_env = internet_env
        self.timeout = timeout
        self.supports_thinking = False
        self.default_thinking = None

    def _resolve_binary(self) -> str:
        """Locate the CodeBuddy CLI binary."""
        if self.binary and Path(self.binary).is_file():
            return self.binary
        found = (
            shutil.which("codebuddy-lowmem")
            or shutil.which("codebuddy")
            or (
                "/opt/cet6-cloud/node_modules/.bin/codebuddy-lowmem"
                if Path("/opt/cet6-cloud/node_modules/.bin/codebuddy-lowmem").is_file()
                else None
            )
        )
        if not found:
            raise RuntimeError("CodeBuddy CLI binary (codebuddy-lowmem / codebuddy) not found")
        return found

    @staticmethod
    def _format_messages(messages: list[dict[str, str]]) -> str:
        """Combine OpenAI-style messages into a single bounded prompt."""
        parts: list[str] = []
        for msg in messages:
            role = str(msg.get("role") or "user").strip().lower()
            content = str(msg.get("content") or "").strip()
            if not content:
                continue
            if role == "system":
                parts.append(f"[System Instructions]\n{content}")
            elif role == "assistant":
                parts.append(f"[Assistant]\n{content}")
            else:
                parts.append(f"[User]\n{content}")
        return "\n\n".join(parts)

    @staticmethod
    def _parse_stream_json(stream: str, default_model: str) -> LLMResponse:
        """Parse NDJSON output emitted by CodeBuddy `--output-format stream-json`."""
        results: list[dict[str, Any]] = []
        observed_model = default_model

        for raw_line in stream.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue

            if event.get("type") == "assistant":
                message = event.get("message") or {}
                if isinstance(message, dict):
                    if message.get("model"):
                        observed_model = str(message["model"])
                    content_blocks = message.get("content") or []
                    if any(
                        isinstance(block, dict) and block.get("type") == "tool_use"
                        for block in content_blocks
                    ):
                        raise RuntimeError("CodeBuddy attempted an unauthorized tool_use")

            if event.get("type") == "result":
                results.append(event)

        if len(results) != 1:
            raise RuntimeError(f"CodeBuddy returned {len(results)} result events (expected 1)")
        final = results[0]
        if final.get("is_error") or final.get("subtype") != "success":
            raise RuntimeError(f"CodeBuddy returned error result: {final.get('result')!r}")

        content = final.get("result")
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError("CodeBuddy returned empty result text")

        usage_raw = final.get("usage") if isinstance(final.get("usage"), dict) else {}
        prompt_tokens = int(usage_raw.get("input_tokens", 0) or 0)
        completion_tokens = int(usage_raw.get("output_tokens", 0) or 0)
        cache_hit = int(usage_raw.get("cache_read_input_tokens", 0) or 0)
        cache_miss = max(0, prompt_tokens - cache_hit) if cache_hit else prompt_tokens

        return LLMResponse(
            content=content,
            usage=Usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                prompt_cache_hit_tokens=cache_hit,
                prompt_cache_miss_tokens=cache_miss,
            ),
            model=observed_model,
        )

    def _invoke(self, binary: str, model: str, prompt: str) -> LLMResponse:
        """Run one isolated CodeBuddy CLI turn and parse its output."""
        with tempfile.TemporaryDirectory(prefix="ai-kb-cb-") as scratch:
            env = {
                "HOME": scratch,
                "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
                "LANG": "C.UTF-8",
                "TZ": os.environ.get("TZ", "Asia/Shanghai"),
                "CODEBUDDY_INTERNET_ENVIRONMENT": self.internet_env,
                "CODEBUDDY_API_KEY": self.api_key,
                "CODEBUDDY_CONFIG_DIR": str(Path(scratch) / ".codebuddy"),
            }
            argv = [
                binary,
                "-p",
                "--model",
                model,
                "--tools",
                "",
                "--strict-mcp-config",
                "--no-session-persistence",
                "--permission-mode",
                "dontAsk",
                "--max-turns",
                "1",
                "--output-format",
                "stream-json",
            ]
            proc = subprocess.run(
                argv,
                env=env,
                cwd=scratch,
                input=prompt,
                encoding="utf-8",
                capture_output=True,
                timeout=self.timeout,
            )
            if proc.returncode != 0:
                stderr_tail = (proc.stderr or proc.stdout or "").strip()[-300:]
                raise RuntimeError(
                    f"CodeBuddy CLI exited with {proc.returncode}: {stderr_tail}"
                )
            return self._parse_stream_json(proc.stdout, default_model=model)

    def chat(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int = 2000,
        thinking: bool | None = None,
    ) -> LLMResponse:
        """Send messages to CodeBuddy CLI, optionally falling back to secondary model."""
        del temperature, max_tokens, thinking
        binary = self._resolve_binary()
        prompt = self._format_messages(messages)
        try:
            return self._invoke(binary, self.model, prompt)
        except Exception as primary_exc:
            if self.fallback_model and self.fallback_model != self.model:
                logger.warning(
                    "CodeBuddy model %s failed (%s); trying fallback model %s",
                    self.model,
                    primary_exc,
                    self.fallback_model,
                )
                return self._invoke(binary, self.fallback_model, prompt)
            raise

    def close(self) -> None:
        """No persistent network client to close."""


class FallbackProvider(LLMProvider):
    """Wrap a primary provider with automatic fallback when primary fails."""

    def __init__(
        self,
        primary: LLMProvider,
        fallback_provider_name: str,
        primary_name: str = "primary",
    ) -> None:
        self.primary = primary
        self.primary_name = primary_name
        self.fallback_provider_name = fallback_provider_name
        self._fallback: LLMProvider | None = None
        self.api_key = primary.api_key
        self.base_url = primary.base_url
        self.model = primary.model
        self.supports_thinking = primary.supports_thinking
        self.default_thinking = primary.default_thinking

    def _get_fallback(self) -> LLMProvider:
        if self._fallback is None:
            self._fallback = _create_single_provider(self.fallback_provider_name)
        return self._fallback

    def chat(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.7,
        max_tokens: int = 2000,
        thinking: bool | None = None,
    ) -> LLMResponse:
        """Try primary provider; on failure seamlessly switch to fallback."""
        try:
            return self.primary.chat(
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                thinking=thinking,
            )
        except Exception as exc:
            logger.warning(
                "Primary provider %s failed (%s); falling back to %s",
                self.primary_name,
                exc,
                self.fallback_provider_name,
            )
            fallback = self._get_fallback()
            return fallback.chat(
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                thinking=thinking,
            )

    def close(self) -> None:
        """Close primary and (if created) fallback providers."""
        try:
            self.primary.close()
        finally:
            if self._fallback is not None:
                self._fallback.close()


PROVIDER_CONFIG: dict[str, dict[str, Any]] = {
    "deepseek": {
        "api_key_env": "DEEPSEEK_API_KEY",
        "base_url_env": "DEEPSEEK_BASE_URL",
        "model_env": "DEEPSEEK_MODEL",
        "default_base_url": "https://api.deepseek.com",
        "default_model": "deepseek-flash",
        "supports_thinking": True,
        "default_thinking": False,
    },
    "qwen": {
        "api_key_env": "QWEN_API_KEY",
        "base_url_env": "QWEN_BASE_URL",
        "model_env": "QWEN_MODEL",
        "default_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "default_model": "qwen-plus",
    },
    "openai": {
        "api_key_env": "OPENAI_API_KEY",
        "base_url_env": "OPENAI_BASE_URL",
        "model_env": "OPENAI_MODEL",
        "default_base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
    },
    "minimax": {
        "api_key_env": "MINIMAX_API_KEY",
        "base_url_env": "MINIMAX_BASE_URL",
        "model_env": "MINIMAX_MODEL",
        "default_base_url": "https://api.minimax.cn/v1",
        "default_model": "DeepSeek-Flash",
        # MiniMax accepts the same thinking switch as DeepSeek; keep reasoning
        # off so structured JSON replies are not truncated by reasoning tokens.
        "supports_thinking": True,
        "default_thinking": False,
    },
    "codebuddy": {
        "api_key_env": "CODEBUDDY_API_KEY",
        "base_url_env": "CODEBUDDY_BASE_URL",
        "model_env": "CODEBUDDY_MODEL",
        "default_base_url": "cli://codebuddy",
        "default_model": "deepseek-v4.1-flash",
    },
}

RETIRED_DEEPSEEK_MODELS = {"deepseek-chat", "deepseek-reasoner"}


def _create_single_provider(
    provider_name: str,
    model_override: str | None = None,
) -> LLMProvider:
    """Create one concrete LLM provider without fallback wrapping."""
    name = provider_name.strip().lower()
    if name not in PROVIDER_CONFIG:
        known = ", ".join(sorted(PROVIDER_CONFIG))
        raise ValueError(f"Unknown LLM provider: {name}. Known: {known}")

    config = PROVIDER_CONFIG[name]
    api_key = os.getenv(config["api_key_env"], "")
    if not api_key:
        raise RuntimeError(f"Missing API key env var: {config['api_key_env']}")

    model = model_override or os.getenv(config["model_env"], config["default_model"])
    if name == "codebuddy":
        fallback_model = os.getenv(
            "CODEBUDDY_FALLBACK_MODEL",
            "deepseek-v4.1-flash-paid",
        ).strip()
        logger.info("Creating LLM provider: provider=codebuddy model=%s", model)
        return CodeBuddyCLIProvider(
            api_key=api_key,
            model=model,
            binary=os.getenv("CODEBUDDY_BIN", "").strip() or None,
            fallback_model=fallback_model or None,
            internet_env=os.getenv("CODEBUDDY_INTERNET_ENVIRONMENT", "internal"),
        )

    base_url = os.getenv(config["base_url_env"], config["default_base_url"])
    if name == "deepseek" and model in RETIRED_DEEPSEEK_MODELS:
        raise ValueError(
            f"DeepSeek model '{model}' was retired on 2026-07-24; "
            "use deepseek-flash or deepseek-v4-pro."
        )

    logger.info("Creating LLM provider: provider=%s model=%s", name, model)
    return OpenAICompatibleProvider(
        api_key=api_key,
        base_url=base_url,
        model=model,
        supports_thinking=bool(config.get("supports_thinking", False)),
        default_thinking=config.get("default_thinking"),
    )


def create_provider(
    provider_name: str | None = None,
    model_override: str | None = None,
) -> LLMProvider:
    """Create an LLM provider from environment variables.

    When ``LLM_FALLBACK_PROVIDER`` is configured and differs from the selected
    primary provider, returns a :class:`FallbackProvider` that transparently
    switches to the fallback provider if the primary fails.

    Args:
        provider_name: Provider id: ``deepseek``, ``qwen``, ``openai``,
            ``minimax``, or ``codebuddy``. Defaults to ``LLM_PROVIDER``,
            then ``deepseek``.
        model_override: Optional model name for this provider instance.

    Returns:
        Configured provider instance.

    Raises:
        ValueError: If the provider is unknown.
        RuntimeError: If the provider API key is missing.
    """
    name = (provider_name or os.getenv("LLM_PROVIDER", "deepseek")).strip().lower()
    fallback_name = os.getenv("LLM_FALLBACK_PROVIDER", "").strip().lower()
    if fallback_name == name:
        fallback_name = ""

    try:
        primary = _create_single_provider(name, model_override=model_override)
    except RuntimeError:
        if fallback_name and fallback_name in PROVIDER_CONFIG:
            logger.warning(
                "Primary provider %s unavailable; starting directly with %s",
                name,
                fallback_name,
            )
            return _create_single_provider(fallback_name)
        raise

    if fallback_name and fallback_name in PROVIDER_CONFIG:
        fallback_key_env = PROVIDER_CONFIG[fallback_name]["api_key_env"]
        if os.getenv(fallback_key_env, "").strip():
            return FallbackProvider(
                primary=primary,
                fallback_provider_name=fallback_name,
                primary_name=name,
            )

    return primary


def chat_with_retry(
    provider: LLMProvider,
    messages: list[dict[str, str]],
    temperature: float = 0.7,
    max_tokens: int = 2000,
    max_retries: int = 3,
    backoff_base: float = 2.0,
    thinking: bool | None = None,
) -> LLMResponse:
    """Call chat with retry and exponential backoff.

    Args:
        provider: Configured provider instance.
        messages: OpenAI-style chat messages.
        temperature: Sampling temperature.
        max_tokens: Maximum generated tokens.
        max_retries: Maximum attempts, including the first call.
        backoff_base: Exponential backoff base in seconds.
        thinking: Optional provider reasoning-mode override.

    Returns:
        Normalized LLM response.
    """
    if isinstance(provider, FallbackProvider):
        try:
            return chat_with_retry(
                provider.primary,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                max_retries=max_retries,
                backoff_base=backoff_base,
                thinking=thinking,
            )
        except Exception as exc:
            logger.warning(
                "Primary provider %s failed after retries (%s); falling back to %s",
                provider.primary_name,
                exc,
                provider.fallback_provider_name,
            )
            fallback = provider._get_fallback()
            return fallback.chat(
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                thinking=thinking,
            )

    last_error: Exception | None = None
    retryable = (
        httpx.HTTPStatusError,
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.ReadTimeout,
        httpx.RemoteProtocolError,
    )

    for attempt in range(1, max_retries + 1):
        try:
            return provider.chat(
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                thinking=thinking,
            )
        except retryable as exc:
            last_error = exc
            if isinstance(exc, httpx.HTTPStatusError):
                status = exc.response.status_code
                if status not in {408, 409, 429, 500, 502, 503, 504}:
                    raise

            if attempt == max_retries:
                break

            wait_time = backoff_base ** (attempt - 1)
            logger.warning(
                "LLM call failed on attempt %s/%s; retrying in %.1fs: %s",
                attempt,
                max_retries,
                wait_time,
                exc,
            )
            time.sleep(wait_time)

    if last_error is None:
        raise RuntimeError("LLM call failed without an exception")
    raise last_error


def quick_chat(
    prompt: str,
    system: str = "你是一个 AI 技术分析助手。",
    provider_name: str | None = None,
    model: str | None = None,
    temperature: float = 0.2,
    max_tokens: int = 512,
    thinking: bool | None = None,
) -> str:
    """Call the configured model with one prompt and return text only."""
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": prompt},
    ]
    provider = create_provider(provider_name, model_override=model)
    try:
        response = chat_with_retry(
            provider,
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            thinking=thinking,
        )
        cost = estimate_cost(response.model or provider.model, response.usage)
        logger.info(
            "Token usage: prompt=%s completion=%s total=%s estimated_cost=$%.6f",
            response.usage.prompt_tokens,
            response.usage.completion_tokens,
            response.usage.total_tokens,
            cost,
        )
        return response.content
    finally:
        provider.close()


def chat(
    prompt: str,
    system: str = "你是一个 AI 技术分析助手。",
    provider: str | None = None,
    model: str | None = None,
    temperature: float = 0.2,
    max_tokens: int = 512,
    max_retries: int = 3,
    thinking: bool | None = None,
) -> dict[str, Any]:
    """Convenience function returning content and usage as a dictionary."""
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": prompt},
    ]
    llm = create_provider(provider, model_override=model)
    try:
        response = chat_with_retry(
            llm,
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            max_retries=max_retries,
            thinking=thinking,
        )
        result = response.to_dict()
        result["estimated_cost_usd"] = estimate_cost(
            response.model or llm.model,
            response.usage,
        )
        return result
    finally:
        llm.close()


def main() -> int:
    """Run a minimal connectivity test for the configured provider."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    provider = os.getenv("LLM_PROVIDER", "deepseek")
    logger.info("Running model client test with provider=%s", provider)

    try:
        result = chat(
            "用一句话解释什么是 AI Agent。",
            max_tokens=128,
        )
    except Exception:
        logger.exception("Model client test failed")
        return 1

    logger.info("Response: %s", result["content"])
    logger.info("Usage: %s", result["usage"])
    logger.info("Estimated cost: $%.6f", result["estimated_cost_usd"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
