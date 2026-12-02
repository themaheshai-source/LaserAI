"""Unit tests for Ergo AI provider configuration and multilingual identity behavior."""

from __future__ import annotations

import unittest

from backend.app.config import Settings
from backend.app.providers.base import ProviderNotConfiguredError
from backend.app.providers.ergo import (
    ErgoProvider,
    build_ergo_system_prompt,
    detect_identity_language_hint,
)


class TestErgoProvider(unittest.TestCase):
    def test_missing_config_raises_explicit_error(self):
        unconfigured = Settings(
            app_env="production",
            ergo_api_key="",
            ergo_api_base_url="",
            ergo_model_name="",
        )
        provider = ErgoProvider(settings=unconfigured)
        with self.assertRaises(ProviderNotConfiguredError):
            provider.generate([{"role": "user", "content": "Hello"}])

    def test_identity_prompt_and_language_detection(self):
        prompt = build_ergo_system_prompt("product_only")
        self.assertIn("Ergo", prompt)
        self.assertIn("LaserAI", prompt)
        self.assertEqual(detect_identity_language_hint("Who are you?"), "en")
        self.assertEqual(detect_identity_language_hint("Are you ChatGPT?"), "en")
        self.assertEqual(detect_identity_language_hint("तुम कौन हो?"), "hi")
        self.assertEqual(detect_identity_language_hint("कौन-सा मॉडल हो?"), "hi")


if __name__ == "__main__":
    unittest.main()
