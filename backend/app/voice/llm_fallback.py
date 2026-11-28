"""Intent parsing, layer 2: Claude classifies utterances the rules could not, and answers short
cooking questions.

Off the critical path: it runs only for UNKNOWN / OTHER_QUESTION results from layer 1, with a
hard timeout, so deterministic commands never wait for it. The output is a strict JSON schema
(structured outputs) with an enumerated intent list. Answers to cooking questions become a
``QuestionAnswered`` event: spoken, logged, and never able to change session state. Instruction
speech never comes from here (design decision 5).

Enabled only when an Anthropic credential is configured (``ANTHROPIC_API_KEY`` or
``ANTHROPIC_AUTH_TOKEN``). Without one, unclassified speech gets the deterministic help prompt.

Model: ``claude-opus-5-5`` at ``effort: low`` by default (override with ``VOICE_LLM_MODEL``).
Server-side refusal fallbacks (``fallbacks: "default"``) are enabled so a declined request is
retried on another model inside the same call.
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from typing import Any, Literal

from anthropic.types.beta import BetaOutputConfigParam
from pydantic import BaseModel, Field

from app.domain.events import Intent
from app.domain.recipe import Recipe, Step
from app.voice.intents import ParsedIntent

log = logging.getLogger(__name__)

#: Intents the model may choose (structural ones like START / SET_TIMER stay rule-only).
LLM_INTENTS = (
    "repeat", "say_differently", "done", "skip", "back", "pause", "wait", "resume", "continue",
    "time_left", "whats_next", "how_much", "close_enough", "remove_some", "override_container",
    "stop_session", "speak_slower", "speak_faster", "louder", "quieter", "confirm_yes",
    "confirm_no", "other_question", "unknown",
)  # fmt: skip

#: Layer-2 intents carry this confidence, below the engine's confirmation threshold (0.75), so a
#: skip / back / stop-session the model inferred is always confirmed by voice first.
LLM_CONFIDENCE = 0.7


class LLMIntentOutput(BaseModel):
    """Structured output schema for the classifier."""

    intent: Literal[
        "repeat", "say_differently", "done", "skip", "back", "pause", "wait", "resume",
        "continue", "time_left", "whats_next", "how_much", "close_enough", "remove_some",
        "override_container", "stop_session", "speak_slower", "speak_faster", "louder",
        "quieter", "confirm_yes", "confirm_no", "other_question", "unknown",
    ]  # fmt: skip
    slot: str | None = Field(
        default=None, description="Ingredient name for override_container / how_much, else null"
    )
    answer: str | None = Field(
        default=None,
        description="Only for other_question: a spoken answer of at most two short sentences",
    )


SYSTEM = """You classify one utterance a home cook said to a voice cooking assistant.

Pick exactly one intent:
- repeat / say_differently: hear the current instruction again (verbatim / reworded)
- done: they finished the current step ("okay", "next", "it's in")
- skip, back: skip this step / go to the previous step
- pause, wait: pause the session / hold on a moment; resume, continue: carry on afterwards
- time_left, whats_next, how_much: questions about timers, the next step, the amount needed
- close_enough: accept the amount on the scale; remove_some: they poured too much
- override_container: they say the container is actually a different ingredient (slot = it)
- stop_session: end the whole cooking session
- speak_slower, speak_faster, louder, quieter: adjust the assistant's voice
- confirm_yes, confirm_no: answering a yes/no question
- other_question: a cooking question (substitutions, technique, why). Put a helpful, safe
  answer of at most two short sentences in `answer`, suitable for reading aloud.
- unknown: not addressed to the assistant, or unclear.

Rules: prefer unknown over guessing. Never describe recipe steps or quantities in `answer`
(the recipe engine does that); answer only the question asked. Food-safety questions get a
cautious answer."""


def _context(recipe: Recipe | None, step: Step | None) -> str:
    if recipe is None:
        return "No recipe is active."
    lines = [f"Recipe: {recipe.title}."]
    if step is not None:
        lines.append(f"Current step {step.order}/{len(recipe.steps)}: {step.instruction_text}")
    lines.append("Ingredients: " + ", ".join(i.name for i in recipe.ingredients) + ".")
    return "\n".join(lines)


def credentials_available(env: dict[str, str] | None = None) -> bool:
    """Whether an Anthropic credential is configured in the environment."""
    e = os.environ if env is None else env
    return bool(e.get("ANTHROPIC_API_KEY") or e.get("ANTHROPIC_AUTH_TOKEN"))


@dataclass(frozen=True)
class LLMResult:
    """Layer-2 outcome."""

    parsed: ParsedIntent
    latency_ms: float


class ClaudeIntentFallback:
    """Async layer-2 classifier using the Anthropic SDK."""

    def __init__(
        self,
        client: Any | None = None,
        model: str = "claude-opus-5-5",
        timeout_s: float = 2.5,
        effort: Literal["low", "medium", "high", "xhigh", "max"] = "low",
    ) -> None:
        if client is None:
            import anthropic

            client = anthropic.AsyncAnthropic(max_retries=0, timeout=timeout_s)
        self.client = client
        self.model = model
        self.timeout_s = timeout_s
        self.effort = effort

    async def classify(
        self, text: str, recipe: Recipe | None = None, step: Step | None = None
    ) -> LLMResult | None:
        """Classify ``text``; None on timeout, error, refusal, or an unusable answer."""
        import anthropic

        loop = asyncio.get_running_loop()
        t0 = loop.time()
        output_config: BetaOutputConfigParam = {"effort": self.effort}
        try:
            resp = await asyncio.wait_for(
                self.client.beta.messages.parse(
                    model=self.model,
                    max_tokens=2048,
                    system=SYSTEM,
                    messages=[
                        {
                            "role": "user",
                            "content": f"{_context(recipe, step)}\n\nUtterance: {text!r}",
                        }
                    ],
                    output_format=LLMIntentOutput,
                    output_config=output_config,
                    betas=["server-side-fallback-2026-07-01"],
                    fallbacks="default",
                ),
                timeout=self.timeout_s,
            )
        except TimeoutError:
            log.warning("LLM fallback timed out after %.1fs", self.timeout_s)
            return None
        except anthropic.RateLimitError:
            log.warning("LLM fallback rate limited")
            return None
        except anthropic.APIStatusError as e:
            log.warning("LLM fallback API error %s", e.status_code)
            return None
        except anthropic.APIConnectionError:
            log.warning("LLM fallback connection error")
            return None
        ms = (loop.time() - t0) * 1000
        if resp.stop_reason == "refusal" or resp.parsed_output is None:
            log.info("LLM fallback declined (%s)", resp.stop_reason)
            return None
        out: LLMIntentOutput = resp.parsed_output
        intent = Intent(out.intent)
        if intent is Intent.OTHER_QUESTION and not (out.answer and out.answer.strip()):
            return None
        answer = out.answer.strip()[:400] if out.answer else None
        return LLMResult(
            ParsedIntent(
                intent,
                slot=(out.slot or None),
                confidence=LLM_CONFIDENCE,
                layer="llm",
                matched=self.model,
                answer=answer if intent is Intent.OTHER_QUESTION else None,
            ),
            round(ms, 1),
        )
