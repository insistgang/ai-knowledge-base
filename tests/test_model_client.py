"""Tests for the OpenAI-compatible LLM client."""

from __future__ import annotations

import os
import unittest
from typing import Any
from unittest.mock import patch

from pipeline.model_client import Usage, create_provider, estimate_cost


class StubResponse:
    """Minimal successful HTTP response used by the provider tests."""

    def raise_for_status(self) -> None:
        """Match the httpx response contract for a successful request."""

    def json(self) -> dict[str, Any]:
        """Return a DeepSeek V4-compatible chat completion payload."""
        return {
            "model": "deepseek-v4-flash",
            "choices": [{"message": {"content": '{"ok": true}'}}],
            "usage": {
                "prompt_tokens": 100,
                "prompt_cache_hit_tokens": 40,
                "prompt_cache_miss_tokens": 60,
                "completion_tokens": 20,
                "total_tokens": 120,
            },
        }


class RecordingClient:
    """Record one outgoing request without contacting an external API."""

    def __init__(self) -> None:
        self.url = ""
        self.payload: dict[str, Any] = {}

    def post(
        self,
        url: str,
        json: dict[str, Any],
        headers: dict[str, str],
    ) -> StubResponse:
        """Capture the request and return a deterministic response."""
        del headers
        self.url = url
        self.payload = json
        return StubResponse()

    def close(self) -> None:
        """Match the httpx client close contract."""


class DeepSeekV4ConfigurationTest(unittest.TestCase):
    """Verify that fresh DeepSeek configuration uses the current V4 API."""

    def test_default_provider_uses_flash_and_current_base_url(self) -> None:
        with patch.dict(
            os.environ,
            {"DEEPSEEK_API_KEY": "test-key"},
            clear=True,
        ):
            provider = create_provider("deepseek")

        try:
            self.assertEqual(provider.model, "deepseek-flash")
            self.assertEqual(provider.base_url, "https://api.deepseek.com")
        finally:
            provider.close()

    def test_default_request_disables_thinking_for_structured_output(self) -> None:
        with patch.dict(
            os.environ,
            {"DEEPSEEK_API_KEY": "test-key"},
            clear=True,
        ):
            provider = create_provider("deepseek")

        provider.client.close()
        recording_client = RecordingClient()
        provider.client = recording_client  # type: ignore[assignment]

        try:
            response = provider.chat(
                messages=[{"role": "user", "content": "Return JSON"}],
                max_tokens=64,
            )
        finally:
            provider.close()

        self.assertEqual(
            recording_client.url,
            "https://api.deepseek.com/chat/completions",
        )
        self.assertEqual(
            recording_client.payload["thinking"],
            {"type": "disabled"},
        )
        self.assertEqual(response.usage.prompt_cache_hit_tokens, 40)
        self.assertEqual(response.usage.prompt_cache_miss_tokens, 60)

    def test_request_can_explicitly_enable_thinking(self) -> None:
        with patch.dict(
            os.environ,
            {"DEEPSEEK_API_KEY": "test-key"},
            clear=True,
        ):
            provider = create_provider("deepseek")

        provider.client.close()
        recording_client = RecordingClient()
        provider.client = recording_client  # type: ignore[assignment]

        try:
            provider.chat(
                messages=[{"role": "user", "content": "Think carefully"}],
                max_tokens=64,
                thinking=True,
            )
        finally:
            provider.close()

        self.assertEqual(
            recording_client.payload["thinking"],
            {"type": "enabled"},
        )

    def test_retired_model_aliases_fail_with_migration_guidance(self) -> None:
        for retired_model in ("deepseek-chat", "deepseek-reasoner"):
            with (
                self.subTest(model=retired_model),
                patch.dict(
                    os.environ,
                    {
                        "DEEPSEEK_API_KEY": "test-key",
                        "DEEPSEEK_MODEL": retired_model,
                    },
                    clear=True,
                ),
                self.assertRaisesRegex(
                    ValueError,
                    "deepseek-flash.*deepseek-v4-pro",
                ),
            ):
                create_provider("deepseek")


class DeepSeekFlashCostTest(unittest.TestCase):
    """Verify cache-aware cost estimates against current Flash USD prices."""

    def test_flash_cost_uses_cache_hit_and_miss_token_rates(self) -> None:
        usage = Usage(
            prompt_tokens=1000,
            prompt_cache_hit_tokens=250,
            prompt_cache_miss_tokens=750,
            completion_tokens=500,
        )

        cost = estimate_cost("deepseek-flash", usage)

        expected = 250 / 1_000_000 * 0.003
        expected += 750 / 1_000_000 * 0.15
        expected += 500 / 1_000_000 * 0.60
        self.assertAlmostEqual(cost, expected)

    def test_legacy_flash_alias_bills_at_flash_price(self) -> None:
        usage = Usage(
            prompt_tokens=1000,
            prompt_cache_hit_tokens=250,
            prompt_cache_miss_tokens=750,
            completion_tokens=500,
        )

        self.assertAlmostEqual(
            estimate_cost("deepseek-v4-flash", usage),
            estimate_cost("deepseek-flash", usage),
        )

    def test_missing_cache_breakdown_is_billed_at_cache_miss_rate(self) -> None:
        usage = Usage(prompt_tokens=1000, completion_tokens=500)

        cost = estimate_cost("deepseek-flash", usage)

        expected = 1000 / 1_000_000 * 0.15
        expected += 500 / 1_000_000 * 0.60
        self.assertAlmostEqual(cost, expected)

    def test_minimax_deepseek_flash_uses_reference_price(self) -> None:
        usage = Usage(prompt_tokens=1000, completion_tokens=500)

        self.assertAlmostEqual(
            estimate_cost("DeepSeek-Flash", usage),
            estimate_cost("deepseek-flash", usage),
        )


class MiniMaxProviderTest(unittest.TestCase):
    """Verify the MiniMax OpenAI-compatible provider configuration."""

    def test_minimax_provider_defaults(self) -> None:
        with patch.dict(
            os.environ,
            {"MINIMAX_API_KEY": "test-key"},
            clear=True,
        ):
            provider = create_provider("minimax")

        try:
            self.assertEqual(provider.model, "DeepSeek-Flash")
            self.assertEqual(provider.base_url, "https://api.minimax.cn/v1")
            self.assertTrue(provider.supports_thinking)
            self.assertFalse(provider.default_thinking)
        finally:
            provider.close()

    def test_minimax_request_and_usage_parsing(self) -> None:
        class MiniMaxStubResponse(StubResponse):
            """Return a MiniMax-style payload with cached prompt details."""

            def json(self) -> dict[str, Any]:
                return {
                    "model": "DeepSeek-Flash",
                    "choices": [{"message": {"content": '{"ok": true}'}}],
                    "usage": {
                        "prompt_tokens": 100,
                        "prompt_tokens_details": {"cached_tokens": 40},
                        "completion_tokens": 20,
                        "total_tokens": 120,
                    },
                }

        class MiniMaxRecordingClient(RecordingClient):
            """Capture one request and return the MiniMax stub payload."""

            def post(self, url: str, json: dict[str, Any], headers: dict[str, str]) -> StubResponse:
                super().post(url, json, headers)
                return MiniMaxStubResponse()

        with patch.dict(
            os.environ,
            {
                "MINIMAX_API_KEY": "test-key",
                "MINIMAX_BASE_URL": "https://api.minimax.cn/v1",
            },
            clear=True,
        ):
            provider = create_provider("minimax")

        provider.client.close()
        recording_client = MiniMaxRecordingClient()
        provider.client = recording_client  # type: ignore[assignment]

        try:
            response = provider.chat(
                messages=[{"role": "user", "content": "Return JSON"}],
                max_tokens=64,
            )
        finally:
            provider.close()

        self.assertEqual(
            recording_client.url,
            "https://api.minimax.cn/v1/chat/completions",
        )
        self.assertEqual(recording_client.payload["model"], "DeepSeek-Flash")
        self.assertEqual(
            recording_client.payload["thinking"],
            {"type": "disabled"},
        )
        self.assertEqual(response.usage.prompt_cache_hit_tokens, 40)
        self.assertEqual(response.usage.prompt_cache_miss_tokens, 60)


class CodeBuddyAndFallbackTest(unittest.TestCase):
    """Verify CodeBuddy CLI parsing, zero-cost pricing, and MiniMax fallback."""

    def test_codebuddy_stream_json_parsing_and_zero_cost(self) -> None:
        import json
        from pipeline.model_client import CodeBuddyCLIProvider

        stream = "\n".join([
            json.dumps({
                "type": "assistant",
                "message": {
                    "model": "deepseek-v4.1-flash-free",
                    "content": [{"type": "text", "text": '{"ok": true}'}],
                },
            }),
            json.dumps({
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": '{"ok": true}',
                "usage": {
                    "input_tokens": 500,
                    "output_tokens": 40,
                    "cache_read_input_tokens": 100,
                },
            }),
        ])
        resp = CodeBuddyCLIProvider._parse_stream_json(stream, "deepseek-v4.1-flash")
        self.assertEqual(resp.content, '{"ok": true}')
        self.assertEqual(resp.model, "deepseek-v4.1-flash-free")
        self.assertEqual(resp.usage.prompt_tokens, 500)
        self.assertEqual(resp.usage.completion_tokens, 40)
        self.assertEqual(resp.usage.prompt_cache_hit_tokens, 100)
        self.assertEqual(estimate_cost(resp.model, resp.usage), 0.0)

    def test_codebuddy_rejects_unauthorized_tool_use(self) -> None:
        import json
        from pipeline.model_client import CodeBuddyCLIProvider

        stream = "\n".join([
            json.dumps({
                "type": "assistant",
                "message": {
                    "model": "deepseek-v4.1-flash-free",
                    "content": [{"type": "tool_use", "name": "bash"}],
                },
            }),
            json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "{}"}),
        ])
        with self.assertRaises(RuntimeError):
            CodeBuddyCLIProvider._parse_stream_json(stream, "deepseek-v4.1-flash")

    def test_minimax_falls_back_to_codebuddy_on_quota_error(self) -> None:
        import httpx
        from pipeline.model_client import (
            CodeBuddyCLIProvider,
            FallbackProvider,
            LLMResponse,
            chat_with_retry,
        )

        with patch.dict(
            os.environ,
            {
                "MINIMAX_API_KEY": "minimax-key",
                "CODEBUDDY_API_KEY": "cb-key",
                "LLM_FALLBACK_PROVIDER": "codebuddy",
            },
            clear=True,
        ):
            provider = create_provider("minimax")
            self.assertIsInstance(provider, FallbackProvider)

            req = httpx.Request("POST", "https://api.minimax.cn/v1/chat/completions")
            resp_402 = httpx.Response(402, request=req)
            err_402 = httpx.HTTPStatusError("Payment Required", request=req, response=resp_402)
            fallback_resp = LLMResponse(
                content='{"fallback": true}',
                usage=Usage(prompt_tokens=10, completion_tokens=5),
                model="deepseek-v4.1-flash-free",
            )
            try:
                with (
                    patch.object(provider.primary, "chat", side_effect=err_402),
                    patch.object(CodeBuddyCLIProvider, "chat", return_value=fallback_resp) as cb_chat,
                ):
                    result = chat_with_retry(
                        provider,
                        messages=[{"role": "user", "content": "hi"}],
                    )
            finally:
                provider.close()

        self.assertEqual(result.content, '{"fallback": true}')
        self.assertEqual(result.model, "deepseek-v4.1-flash-free")
        cb_chat.assert_called_once()


if __name__ == "__main__":
    unittest.main()
