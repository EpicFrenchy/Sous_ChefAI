"""Voice activity detection.

``StreamingVAD`` buffers 20 ms mic frames into each model's native window and yields one speech
probability per window:

- ``SileroVAD`` (preferred): Silero VAD v5 ONNX model run with onnxruntime. 512-sample (32 ms)
  windows with a 64-sample context and a recurrent state. Vendored model, MIT license
  (``app/voice/models/SILERO_LICENSE``).
- ``WebRtcVAD`` (fallback): Google's WebRTC GMM VAD, 30 ms windows, binary decisions (0 or 1).
  Faster, but worse in noise.

VAD output is a HEURISTIC signal (design decision 7): kitchen noise such as running water or a
mixer can read as speech. The endpointer and the STT garbage filter downstream exist because of
that.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

from app.voice.audio import F32, float_to_pcm16
from app.voice.models import SILERO_VAD_ONNX

SAMPLE_RATE = 16_000


@dataclass(frozen=True)
class VadWindow:
    """One VAD decision: probability of speech in ``samples`` ending at ``end_sample``."""

    prob: float
    samples: F32
    end_sample: int


class VadModel(Protocol):
    """A frame-level speech probability model."""

    window: int

    def prob(self, window: F32) -> float:
        """Speech probability (0..1) for exactly ``self.window`` samples."""

    def reset(self) -> None:
        """Forget recurrent state (new stream)."""


class SileroVAD:
    """Silero VAD v5 via onnxruntime (no torch)."""

    window = 512
    context = 64

    def __init__(self, model_path: Path = SILERO_VAD_ONNX, threads: int = 1) -> None:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        self._sess = ort.InferenceSession(
            str(model_path), sess_options=opts, providers=["CPUExecutionProvider"]
        )
        self._sr = np.array(SAMPLE_RATE, dtype=np.int64)
        self.reset()

    def reset(self) -> None:
        """Zero the recurrent state and context."""
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._ctx = np.zeros((1, self.context), dtype=np.float32)

    def prob(self, window: F32) -> float:
        """Speech probability for one 512-sample window."""
        x = np.concatenate([self._ctx, window.reshape(1, -1).astype(np.float32)], axis=1)
        out, self._state = self._sess.run(None, {"input": x, "state": self._state, "sr": self._sr})
        self._ctx = x[:, -self.context :]
        return float(out[0][0])


class WebRtcVAD:
    """WebRTC VAD fallback (binary)."""

    window = 480  # 30 ms

    def __init__(self, aggressiveness: int = 2) -> None:
        import webrtcvad

        self._vad = webrtcvad.Vad(aggressiveness)

    def reset(self) -> None:
        """Stateless between windows."""

    def prob(self, window: F32) -> float:
        """1.0 if speech, else 0.0."""
        return 1.0 if self._vad.is_speech(float_to_pcm16(window), SAMPLE_RATE) else 0.0


class ScriptedVAD:
    """Test double: returns probabilities from a script (cycling the last value)."""

    def __init__(self, probs: Iterable[float], window: int = 320) -> None:
        self.window = window
        self._probs = list(probs)
        self._i = 0

    def reset(self) -> None:
        """Restart the script."""
        self._i = 0

    def prob(self, window: F32) -> float:
        """Next scripted probability."""
        p = self._probs[min(self._i, len(self._probs) - 1)] if self._probs else 0.0
        self._i += 1
        return p


class StreamingVAD:
    """Adapts arbitrary frame sizes to a model's window size."""

    def __init__(self, model: VadModel) -> None:
        self.model = model
        self._buf = np.zeros(0, dtype=np.float32)
        self._consumed = 0

    def push(self, frame: F32) -> list[VadWindow]:
        """Add samples; returns a decision for every complete window."""
        self._buf = np.concatenate([self._buf, frame.astype(np.float32)])
        out: list[VadWindow] = []
        w = self.model.window
        while len(self._buf) >= w:
            win, self._buf = self._buf[:w], self._buf[w:]
            self._consumed += w
            out.append(VadWindow(self.model.prob(win), win, self._consumed))
        return out

    def reset(self) -> None:
        """New stream."""
        self.model.reset()
        self._buf = np.zeros(0, dtype=np.float32)
        self._consumed = 0


def make_vad(kind: str = "silero") -> VadModel:
    """Build a VAD by name, falling back to WebRTC if Silero cannot load."""
    if kind == "silero":
        try:
            return SileroVAD()
        except Exception:  # pragma: no cover - only when onnxruntime/model is missing
            return WebRtcVAD()
    if kind == "webrtc":
        return WebRtcVAD()
    raise ValueError(f"unknown VAD {kind!r}")
