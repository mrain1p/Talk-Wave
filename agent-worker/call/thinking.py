"""Telling a model that thinks by default not to, on a phone call.

A caller waits through every token of thinking before the DJ's first word. Some models think
unless told not to: DeepSeek's V4 hybrids by default (up to ~7k thinking tokens, ~70 s on a one-
line answer, measured upstream), and the same models behind the multi-vendor gateways. The call
brain sent no reasoning field at all, so pointing the line at one of them bought a DJ that went
quiet for a minute on every turn.

The rule per provider is the station's own "reasoning off" (SUB/WAVE
`controller/src/llm/internal/provider/capabilities.ts`, REASONING_RULES and CAPS, as of 1.38:
#2097, #2555, #2564, #2605), mirrored rather than re-derived — each id pattern below is one a
gateway answered with a 400 when sent the wrong word, which upstream probed and we would only
rediscover on a live call:

- `openai`: reasoning models only (o-series, gpt-5); dotted GPT-5s (5.1+) take 'none', the rest
  floor at 'minimal'; gpt-4-class models 400 on any effort, so they get nothing.
- `deepseek`, `requesty`: 'none' (Requesty 400s 'minimal' whatever the model).
- `cheaperinference`: OpenAI ids keep OpenAI's rule; Gemini 3+ 400s 'none' there, so nothing;
  every other id 'none'.
- `gateway` (Vercel): Gemma 400s any reasoning field; a Claude that cannot stop thinking takes
  'minimal'; the rest 'none'.
- `ollama`: its OpenAI layer reads only `reasoning_effort` (#2605), and 'none' is think:false.
- `locca`, `openai-compatible` (llama.cpp, vLLM): they read the chat template's switch, not
  `reasoning_effort` — `chat_template_kwargs.enable_thinking = false` in the body.

Not here: `openrouter` (the station sets reasoning only at construction and retries a model that
refuses to run without it, #2092 — a mirror of that is its own change), and the native google
and anthropic plugins, whose models do not think unless asked.
"""

from __future__ import annotations

import re

_OPENAI_ID = re.compile(r"^(?:gpt-|o\d|chatgpt-|codex-)", re.I)
_OPENAI_REASONING_ID = re.compile(r"^(o\d|gpt-5)", re.I)
_DOTTED_GPT5 = re.compile(r"^gpt-5\.\d", re.I)
_GEMMA = re.compile(r"(^|/)gemma-", re.I)
_CLAUDE_MUST_THINK = re.compile(r"claude-(?:(?:opus|sonnet)-5[-.]5|(?:fable|mythos)-5)\b", re.I)
# Cheaper Inference answers 'none' with 400 "Gemini 3 thinking cannot be disabled" on every Gemini
# from 3 on; an id with no generation number counts too (upstream's own pattern).
_CI_GEMINI_REFUSES_NONE = re.compile(r"(?:^|/)gemini-(?![12][.-])", re.I)


def _openai_rule(model: str) -> str | None:
    if not _OPENAI_REASONING_ID.search(model):
        return None
    return "none" if _DOTTED_GPT5.search(model) else "minimal"


def reasoning_effort_off(provider: str, model: str) -> str | None:
    """The `reasoning_effort` that turns thinking off on this provider and model, or None to
    send no field (the provider has no such switch, or 400s on it)."""
    provider, model = str(provider or "").lower(), str(model or "")
    if provider == "openai":
        return _openai_rule(model)
    if provider in ("deepseek", "requesty", "ollama"):
        return "none"
    if provider == "cheaperinference":
        if _OPENAI_ID.search(model):
            return _openai_rule(model)
        return None if _CI_GEMINI_REFUSES_NONE.search(model) else "none"
    if provider == "gateway":
        if _GEMMA.search(model):
            return None
        return "minimal" if _CLAUDE_MUST_THINK.search(model) else "none"
    return None


def no_think_kwargs(provider: str, model: str) -> dict:
    """Keyword arguments for livekit's openai.LLM that keep this leg from thinking."""
    provider = str(provider or "").lower()
    if provider in ("locca", "openai-compatible"):
        return {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}
    effort = reasoning_effort_off(provider, model)
    return {"reasoning_effort": effort} if effort else {}
