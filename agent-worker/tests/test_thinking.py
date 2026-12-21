"""The call brain told not to think: the station's reasoning-off rule, per provider and model.

A caller hears nothing while a model thinks. DeepSeek's V4 hybrids think by default, through
DeepSeek itself and through the multi-vendor gateways, and the call brain sent no reasoning
field at all (upstream found the same on its own legs: #2555, #2564, #2605).
"""

from __future__ import annotations

import os
import unittest
from unittest import mock


class TestTheStationsReasoningOffRuleIsMirrored(unittest.TestCase):
    """Each wrong word here is a 400 upstream probed on a real gateway."""

    def test_each_provider_gets_the_word_it_accepts(self):
        from call.thinking import reasoning_effort_off as off

        cases = [
            ("deepseek", "deepseek-v4-flash", "none"),
            ("requesty", "openai/gpt-5-mini", "none"),          # 400s 'minimal' on any model
            ("ollama", "qwen3", "none"),
            ("openai", "gpt-4.1-mini", None),                  # gpt-4 class: any effort 400s
            ("openai", "gpt-5-mini", "minimal"),
            ("openai", "gpt-5.4-mini", "none"),                # dotted GPT-5s dropped 'minimal'
            ("openai", "o3", "minimal"),
            ("cheaperinference", "gpt-5.4-mini", "none"),
            ("cheaperinference", "gpt-4o", None),
            ("cheaperinference", "deepseek-v4.1-flash", "none"),
            ("cheaperinference", "gemini-3-flash", None),      # "thinking cannot be disabled"
            ("cheaperinference", "gemini-2.5-flash", "none"),
            ("gateway", "google/gemma-3-27b", None),           # any reasoning field 400s Gemma
            ("gateway", "anthropic/claude-sonnet-5.5", "minimal"),
            ("gateway", "deepseek/deepseek-v4", "none"),
            ("google", "gemini-3.1-flash-lite", None),         # native plugins: left alone
            ("anthropic", "claude-sonnet-5", None),
            ("openrouter", "auto", None),
        ]
        for provider, model, want in cases:
            with self.subTest(provider=provider, model=model):
                self.assertEqual(want, off(provider, model))

    def test_a_self_hosted_server_is_told_through_its_chat_template(self):
        from call.thinking import no_think_kwargs

        for provider in ("locca", "openai-compatible"):
            self.assertEqual({"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}},
                             no_think_kwargs(provider, "qwen3"))
        self.assertEqual({}, no_think_kwargs("openai", "gpt-4.1-mini"))


class TestTheBuiltLegCarriesIt(unittest.TestCase):
    """The rule has to reach the client the call actually talks to, fallback leg included,
    because both are built by the same function."""

    def test_deepseek_and_ollama_legs_are_sent_none(self):
        from call.providers import build_llm

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}):
            self.assertEqual("none", build_llm({"llm_provider": "deepseek",
                                                "llm_model": ""})._opts.reasoning_effort)
            self.assertEqual("none", build_llm({"llm_provider": "ollama",
                                                "llm_model": "qwen3"})._opts.reasoning_effort)

    def test_a_model_with_no_switch_is_sent_nothing(self):
        from livekit.agents.types import NOT_GIVEN

        from call.providers import build_llm

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}):
            leg = build_llm({"llm_provider": "openai", "llm_model": "gpt-4.1-mini"})
        self.assertIs(NOT_GIVEN, leg._opts.reasoning_effort)

    def test_locca_carries_the_template_switch(self):
        from call.providers import build_llm

        leg = build_llm({"llm_provider": "locca", "llm_model": "x", "llm_base_url": ""})
        self.assertEqual({"chat_template_kwargs": {"enable_thinking": False}},
                         leg._opts.extra_body)
