"""Simulated voice input and a speech output that models priority/preemption."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from app.domain.actions import Speak, SpeechPriority


@dataclass
class SimulatedVoice:
    """Scripted utterances at timestamps."""

    script: list[tuple[float, str]] = field(default_factory=list)
    _cursor: int = 0

    def add(self, t: float, text: str) -> None:
        """Script an utterance."""
        self.script.append((t, text))
        self.script.sort(key=lambda x: x[0])

    def due(self, t: float) -> list[str]:
        """Utterances with timestamp <= t not yet delivered."""
        out = []
        while self._cursor < len(self.script) and self.script[self._cursor][0] <= t + 1e-9:
            out.append(self.script[self._cursor][1])
            self._cursor += 1
        return out


Outcome = Literal["played", "interrupted", "dropped"]


@dataclass
class Utterance:
    """One speech request and what happened to it."""

    speak: Speak
    requested_at: float
    started_at: float | None = None
    ends_at: float | None = None
    outcome: Outcome | None = None


def speech_seconds(text: str, wps: float = 2.7) -> float:
    """Rough TTS duration: words / words-per-second, minimum 0.5 s."""
    return max(0.5, len(text.split()) / wps)


class SpeechScheduler:
    """Applies the preemption rules from docs/engine_rules.md section 9.

    1. Higher priority preempts the current utterance (which is cut off).
    2. Equal priority queues in order.
    3. A queued CUE is dropped when a newer CUE, CORRECTION or SAFETY arrives.
    4. CHATTER is dropped rather than queued behind anything.
    5. SAFETY is never dropped.
    """

    def __init__(self) -> None:
        self.current: Utterance | None = None
        self.queue: list[Utterance] = []
        self.history: list[Utterance] = []

    def _start(self, u: Utterance, t: float) -> None:
        u.started_at = t
        u.ends_at = t + speech_seconds(u.speak.text)
        self.current = u

    def tick(self, t: float) -> None:
        """Advance playback to time ``t``."""
        while self.current is not None and self.current.ends_at is not None:
            if self.current.ends_at > t:
                return
            self.current.outcome = "played"
            end = self.current.ends_at
            self.current = None
            if self.queue:
                self._start(self.queue.pop(0), end)

    def say(self, speak: Speak, t: float) -> None:
        """Request speech."""
        self.tick(t)
        u = Utterance(speak, t)
        self.history.append(u)
        p = speak.priority
        if p is SpeechPriority.CUE or p > SpeechPriority.INSTRUCTION:
            for q in [q for q in self.queue if q.speak.priority is SpeechPriority.CUE]:
                q.outcome = "dropped"
                self.queue.remove(q)
        if self.current is None:
            self._start(u, t)
            return
        cur = self.current.speak.priority
        if p > cur:
            self.current.outcome = "interrupted"
            self.current.ends_at = t
            self.current = None
            self._start(u, t)
            # Anything queued below the new utterance stays queued (except dropped cues above).
            return
        if p is SpeechPriority.CHATTER:
            u.outcome = "dropped"
            return
        # Keep the queue ordered by priority (stable within equal priority).
        idx = len(self.queue)
        for i, q in enumerate(self.queue):
            if q.speak.priority < p:
                idx = i
                break
        self.queue.insert(idx, u)


class RecordingSpeech:
    """SpeechOutput for simulation: records requests and models playback."""

    def __init__(self, echo: bool = False) -> None:
        self.scheduler = SpeechScheduler()
        self.requests: list[tuple[float, Speak]] = []
        self.echo = echo
        self.lines: list[str] = []

    def say(self, speak: Speak, t: float) -> None:
        """Record and schedule."""
        self.requests.append((t, speak))
        self.scheduler.say(speak, t)
        line = f"[{t:7.1f}s] 🔊 {speak.priority.name:<11} {speak.text}"
        self.lines.append(line)
        if self.echo:
            print(line)
