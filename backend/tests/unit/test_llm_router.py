"""Layer 2 (Claude, via the real SDK on a mock transport) and the intent router's safety rules."""

import asyncio
import json
from typing import Any

import anthropic
import httpx2
import pytest

from app.domain.events import Intent, QuestionAnswered, VoiceCommand
from app.recipes.loader import find_recipe, load_recipe
from app.voice.intent_router import IntentRouter, SelfHearingFilter
from app.voice.llm_fallback import LLM_CONFIDENCE, ClaudeIntentFallback, credentials_available

COOKIES = load_recipe(find_recipe("chocolate_chip_cookies"))


def message(payload: dict[str, Any] | None, stop: str = "end_turn") -> dict[str, Any]:
    content = [{"type": "text", "text": json.dumps(payload)}] if payload is not None else []
    return {
        "id": "msg_test", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
        "content": content, "stop_reason": stop, "stop_sequence": None,
        "usage": {"input_tokens": 50, "output_tokens": 20},
    }  # fmt: skip


def fallback_with(handler) -> tuple[ClaudeIntentFallback, list[dict[str, Any]]]:  # type: ignore[no-untyped-def]
    seen: list[dict[str, Any]] = []

    def wrapped(req: httpx2.Request) -> httpx2.Response:
        seen.append({"body": json.loads(req.content), "beta": req.headers.get("anthropic-beta")})
        resp: httpx2.Response = handler(req)
        return resp

    client = anthropic.AsyncAnthropic(
        api_key="test-key",
        max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(wrapped)),
    )
    return ClaudeIntentFallback(client=client, timeout_s=1.0), seen


async def test_llm_answers_cooking_question_with_strict_schema() -> None:
    fb, seen = fallback_with(
        lambda r: httpx2.Response(
            200,
            json=message(
                {
                    "intent": "other_question",
                    "slot": None,
                    "answer": "Yes, stick margarine works one to one.",
                }
            ),
        )
    )
    step = COOKIES.steps[1]
    res = await fb.classify("could I swap in marge for the butter", COOKIES, step)
    assert res is not None
    assert res.parsed.intent is Intent.OTHER_QUESTION and res.parsed.layer == "llm"
    assert res.parsed.answer == "Yes, stick margarine works one to one."
    body = seen[0]["body"]
    assert body["model"] == "claude-opus-5-5"
    assert body["output_config"]["effort"] == "low"
    schema = body["output_config"]["format"]["schema"]
    assert "other_question" in schema["properties"]["intent"]["enum"]
    assert body["fallbacks"] == "default" and seen[0]["beta"] == "server-side-fallback-2026-07-01"
    assert "Chocolate Chip Cookies" in body["messages"][0]["content"]
    assert "Current step 2/18" in body["messages"][0]["content"]


async def test_llm_intent_gets_low_confidence() -> None:
    fb, _ = fallback_with(
        lambda r: httpx2.Response(
            200, json=message({"intent": "skip", "slot": None, "answer": None})
        )
    )
    res = await fb.classify("let's not bother with this bit")
    assert res is not None and res.parsed.intent is Intent.SKIP
    assert res.parsed.confidence == LLM_CONFIDENCE < 0.75  # engine will confirm it


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(200, json=message(None, stop="refusal")),
        httpx2.Response(
            429, json={"type": "error", "error": {"type": "rate_limit_error", "message": "slow"}}
        ),
        httpx2.Response(
            500, json={"type": "error", "error": {"type": "api_error", "message": "x"}}
        ),
        httpx2.Response(
            200, json=message({"intent": "other_question", "slot": None, "answer": ""})
        ),
    ],
)
async def test_llm_failures_return_none(response: httpx2.Response) -> None:
    fb, _ = fallback_with(lambda r: response)
    assert await fb.classify("hmm") is None


async def test_llm_timeout_returns_none() -> None:
    class Slow:
        class beta:
            class messages:
                @staticmethod
                async def parse(**_: Any) -> None:
                    await asyncio.sleep(5)

    fb = ClaudeIntentFallback(client=Slow(), timeout_s=0.05)
    assert await fb.classify("hmm") is None


def test_credentials_detection() -> None:
    assert not credentials_available({})
    assert credentials_available({"ANTHROPIC_API_KEY": "x"})


# --- router -------------------------------------------------------------------------------


class FakeLLM:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.calls = 0

    async def classify(self, text: str, recipe: Any = None, step: Any = None) -> Any:
        self.calls += 1
        return self.result


async def test_router_rules_first_and_llm_only_when_needed() -> None:
    from app.voice.intents import ParsedIntent
    from app.voice.llm_fallback import LLMResult

    llm = FakeLLM(
        LLMResult(
            ParsedIntent(Intent.OTHER_QUESTION, layer="llm", confidence=0.7, answer="Yes."), 300.0
        )
    )
    r = IntentRouter(llm=llm)  # type: ignore[arg-type]
    res = await r.route("skip this step", 0.95, t=10)
    assert (
        res.accepted
        and isinstance(res.events[0], VoiceCommand)
        and res.events[0].intent is Intent.SKIP
    )
    assert llm.calls == 0
    res = await r.route("can I use margarine instead", 0.9, t=20)
    assert llm.calls == 1 and res.reason == "answered" and res.llm_ms == 300.0
    assert isinstance(res.events[0], QuestionAnswered) and res.events[0].answer == "Yes."


async def test_router_without_llm_unknown_and_question_reach_engine() -> None:
    r = IntentRouter()
    res = await r.route("banana phone", 0.9, t=1)
    assert res.reason == "unknown" and res.events[0].intent is Intent.UNKNOWN  # type: ignore[attr-defined]
    res = await r.route("can I use margarine instead of butter", 0.9, t=2)
    assert res.events[0].intent is Intent.OTHER_QUESTION  # type: ignore[attr-defined]


async def test_barge_in_whitelist_while_assistant_speaks() -> None:
    r = IntentRouter()
    for text in ["stop", "wait", "repeat that", "pause"]:
        assert (await r.route(text, 0.9, t=5, assistant_speaking=True)).accepted, text
    for text in ["skip", "done", "go back", "louder"]:
        res = await r.route(text, 0.9, t=5, assistant_speaking=True)
        assert not res.accepted and res.reason == "assistant_speaking", text


async def test_confidence_flows_into_command() -> None:
    res = await IntentRouter().route("skip", 0.55, t=1)
    assert res.events[0].confidence == 0.55  # type: ignore[attr-defined]


def test_self_hearing_filter() -> None:
    f = SelfHearingFilter()
    f.spoke("Stop. That's 120 grams.", start_t=10.0, end_t=12.0)
    f.spoke("Next, 160 grams of brown sugar.", start_t=12.0, end_t=14.0)
    assert f.is_echo("next 160 grams of brown sugar", 14.5, False)
    assert f.is_echo("that's 120 grams", 13.0, False)
    assert f.is_echo("Stop.", 11.0, True)  # short exact sentence while speaking
    assert not f.is_echo("stop", 40.0, False)  # the user saying stop much later
    assert not f.is_echo("done", 13.0, True)  # not something the assistant said
    assert not f.is_echo("skip this step", 13.0, False)
    assert not f.is_echo("next 160 grams of brown sugar", 40.0, False)  # outside the window


async def test_router_drops_echo() -> None:
    echo = SelfHearingFilter()
    echo.spoke("Did you want to skip this step? Say yes or no.", 5.0, 8.0)
    res = await IntentRouter(echo=echo).route("did you want to skip this step", 0.9, t=8.2)
    assert not res.accepted and res.reason == "self_hearing" and res.events == []
