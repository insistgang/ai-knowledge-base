"""Tests for LLM model routing."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from pipeline.model_client import create_provider
from pipeline.pipeline import read_model_routes, select_analysis_model


class ModelRoutingTest(unittest.TestCase):
    """Verify normal and deep analysis model routing."""

    def test_default_model_routes_use_current_deepseek_models(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            routes = read_model_routes()

        self.assertEqual(routes["normal"], "deepseek-flash")
        self.assertEqual(routes["deep"], "deepseek-v4-pro")
        self.assertEqual(select_analysis_model("normal", routes), "deepseek-flash")
        self.assertEqual(select_analysis_model("deep", routes), "deepseek-v4-pro")

    def test_model_routes_can_be_overridden_by_env(self) -> None:
        with patch.dict(
            os.environ,
            {
                "AI_KB_ANALYSIS_MODEL": "cheap-model",
                "AI_KB_DEEP_ANALYSIS_MODEL": "strong-model",
            },
            clear=True,
        ):
            routes = read_model_routes()

        self.assertEqual(routes["normal"], "cheap-model")
        self.assertEqual(routes["deep"], "strong-model")

    def test_qwen_route_never_receives_a_deepseek_model(self) -> None:
        with patch.dict(
            os.environ,
            {
                "LLM_PROVIDER": "qwen",
                "QWEN_MODEL": "qwen-plus",
                "AI_KB_ANALYSIS_MODEL": "deepseek-v4-flash",
                "AI_KB_DEEP_ANALYSIS_MODEL": "deepseek-v4-pro",
            },
            clear=True,
        ):
            routes = read_model_routes("qwen")

        self.assertEqual(routes["normal"], "qwen-plus")
        self.assertEqual(routes["deep"], "qwen-plus")

    def test_create_provider_accepts_model_override(self) -> None:
        with patch.dict(
            os.environ,
            {
                "DEEPSEEK_API_KEY": "test-key",
                "DEEPSEEK_MODEL": "deepseek-v4-flash",
            },
            clear=True,
        ):
            provider = create_provider("deepseek", model_override="deepseek-v4-flash")

        try:
            self.assertEqual(provider.model, "deepseek-v4-flash")
        finally:
            provider.close()

    def test_minimax_route_defaults_to_deepseek_flash(self) -> None:
        with patch.dict(
            os.environ,
            {"LLM_PROVIDER": "minimax", "MINIMAX_MODEL": "DeepSeek-Flash"},
            clear=True,
        ):
            routes = read_model_routes("minimax")

        self.assertEqual(routes["normal"], "DeepSeek-Flash")
        self.assertEqual(routes["deep"], "DeepSeek-Flash")
        self.assertEqual(select_analysis_model("normal", routes), "DeepSeek-Flash")

    def test_minimax_routes_can_be_overridden_by_env(self) -> None:
        with patch.dict(
            os.environ,
            {
                "AI_KB_MINIMAX_ANALYSIS_MODEL": "DeepSeek-Flash",
                "AI_KB_MINIMAX_DEEP_ANALYSIS_MODEL": "MiniMax-M4",
            },
            clear=True,
        ):
            routes = read_model_routes("minimax")

        self.assertEqual(routes["normal"], "DeepSeek-Flash")
        self.assertEqual(routes["deep"], "MiniMax-M4")

    def test_codebuddy_route_defaults_to_deepseek_v41_flash(self) -> None:
        with patch.dict(os.environ, {"LLM_PROVIDER": "codebuddy"}, clear=True):
            routes = read_model_routes("codebuddy")

        self.assertEqual(routes["normal"], "deepseek-v4.1-flash")
        self.assertEqual(routes["deep"], "deepseek-v4.1-flash")


if __name__ == "__main__":
    unittest.main()
