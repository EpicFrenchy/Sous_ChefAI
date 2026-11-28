"""Turn-taking: who is talking, and whether the mic is listened to.

States: LISTENING -> USER_SPEAKING (VAD onset) -> PROCESSING (endpoint, STT, intent) ->
LISTENING; ASSISTANT_SPEAKING while TTS plays (reported by the browser via the speech queue).

Modes:
- **full** duplex (default): the mic is always processed. The browser's acoustic echo
  cancellation removes most of the assistant's voice; what leaks through is caught by the
  self-hearing filter, and while the assistant speaks only barge-in commands are acted on.
- **half** duplex (fallback for devices whose AEC fails): mic audio is ignored while the
  assistant speaks and for ``tail_s`` after (room echo decays), so it can never hear itself.
  Cost: the user cannot interrupt; they wait for the assistant to finish.
- **push-to-talk** (optional, combines with either): audio is processed only while the button
  is held, plus ``release_tail_s`` so the last word is not clipped.
"""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from typing import Literal

Duplex = Literal["full", "half"]


class TurnState(StrEnum):
    """Conversation state."""

    LISTENING = "listening"
    USER_SPEAKING = "user_speaking"
    PROCESSING = "processing"
    ASSISTANT_SPEAKING = "assistant_speaking"


class TurnManager:
    """Pure-ish state machine (time is passed in); notifies on state changes."""

    def __init__(
        self,
        duplex: Duplex = "full",
        ptt: bool = False,
        tail_s: float = 0.3,
        release_tail_s: float = 0.3,
        on_change: Callable[[TurnState], None] | None = None,
    ) -> None:
        self.duplex: Duplex = duplex
        self.ptt = ptt
        self.tail_s = tail_s
        self.release_tail_s = release_tail_s
        self.on_change = on_change
        self.ptt_pressed = False
        self._ptt_released_at = float("-inf")
        self._assistant = False
        self._assistant_ended_at = float("-inf")
        self._user = False
        self._processing = 0
        self.state = TurnState.LISTENING

    def _update(self) -> None:
        if self._assistant:
            s = TurnState.ASSISTANT_SPEAKING
        elif self._user:
            s = TurnState.USER_SPEAKING
        elif self._processing:
            s = TurnState.PROCESSING
        else:
            s = TurnState.LISTENING
        if s is not self.state:
            self.state = s
            if self.on_change:
                self.on_change(s)

    # --- events -----------------------------------------------------------------------
    def assistant_started(self, t: float) -> None:
        """TTS playback started."""
        self._assistant = True
        self._update()

    def assistant_ended(self, t: float) -> None:
        """TTS playback ended or was interrupted."""
        self._assistant = False
        self._assistant_ended_at = t
        self._update()

    def user_started(self, t: float) -> None:
        """VAD onset."""
        self._user = True
        self._update()

    def user_ended(self, t: float) -> None:
        """Endpoint: the utterance goes to STT."""
        self._user = False
        self._processing += 1
        self._update()

    def user_discarded(self, t: float) -> None:
        """Activity was too short to be an utterance."""
        self._user = False
        self._update()

    def processed(self, t: float) -> None:
        """STT and intent routing finished for one utterance."""
        self._processing = max(0, self._processing - 1)
        self._update()

    def set_ptt(self, pressed: bool, t: float) -> None:
        """Push-to-talk button state."""
        if self.ptt_pressed and not pressed:
            self._ptt_released_at = t
        self.ptt_pressed = pressed

    def configure(self, duplex: Duplex | None = None, ptt: bool | None = None) -> None:
        """Change modes."""
        if duplex is not None:
            self.duplex = duplex
        if ptt is not None:
            self.ptt = ptt
            self.ptt_pressed = False

    # --- queries ----------------------------------------------------------------------
    @property
    def assistant_speaking(self) -> bool:
        """Whether TTS is playing."""
        return self._assistant

    def mic_open(self, t: float) -> bool:
        """Whether mic audio at time ``t`` should be processed at all."""
        if self.ptt and not (self.ptt_pressed or t - self._ptt_released_at < self.release_tail_s):
            return False
        return not (
            self.duplex == "half"
            and (self._assistant or t - self._assistant_ended_at < self.tail_s)
        )
