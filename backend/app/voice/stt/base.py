"""STT interface, result type, and recognition context (biasing)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from app.domain.recipe import Recipe, Step
from app.voice.audio import F32

#: Command words always included in recognition biasing.
COMMAND_WORDS = (
    "done", "next", "okay", "finished", "repeat that", "say that again", "skip", "go back",
    "start", "wait", "hold on", "pause", "resume", "continue", "how much time is left",
    "what's next", "how much", "close enough", "too much", "no, this is", "stop", "slower",
    "faster", "louder", "quieter", "yes", "no",
)  # fmt: skip


@dataclass(frozen=True)
class SttContext:
    """What to bias recognition toward: ingredient names, step context, command words."""

    hotwords: tuple[str, ...] = ()
    prompt: str = ""

    @classmethod
    def for_step(cls, recipe: Recipe | None, step: Step | None = None) -> SttContext:
        """Context from the active recipe (all ingredients, current step's first)."""
        names: list[str] = []
        if recipe is not None:
            if step is not None:
                names += [recipe.ingredient(r).name for r in step.ingredient_refs]
            names += [i.name for i in recipe.ingredients if i.name not in names]
        hot = tuple(dict.fromkeys([*names, *COMMAND_WORDS]))
        prompt = (
            "Cooking assistant commands: done, next, repeat that, skip, go back, start, wait, "
            "pause, resume, continue, how much time is left."
        )
        if names:
            prompt += " Ingredients: " + ", ".join(names) + "."
        return cls(hotwords=hot, prompt=prompt)


@dataclass(frozen=True)
class Transcript:
    """Recognition result."""

    text: str
    confidence: float
    stt_ms: float
    audio_s: float
    provider: str
    #: Why the transcript was rejected as garbage (None = usable).
    rejected: str | None = None
    stats: dict[str, float] = field(default_factory=dict)

    @property
    def usable(self) -> bool:
        """Non-empty and not rejected."""
        return self.rejected is None and bool(self.text.strip())


class STTProvider(Protocol):
    """Transcribes one endpointed utterance (16 kHz mono float)."""

    name: str

    async def transcribe(self, audio: F32, context: SttContext) -> Transcript:
        """Recognize speech in ``audio``."""


class FakeSTT:
    """Test double: returns scripted texts in order (or a fixed text)."""

    name = "fake"

    def __init__(self, texts: list[str] | None = None, confidence: float = 0.95) -> None:
        self.texts = list(texts or [])
        self.confidence = confidence
        self.contexts: list[SttContext] = []

    async def transcribe(self, audio: F32, context: SttContext) -> Transcript:
        """Next scripted text."""
        self.contexts.append(context)
        text = self.texts.pop(0) if self.texts else ""
        return Transcript(text, self.confidence, 1.0, len(audio) / 16000, self.name)
