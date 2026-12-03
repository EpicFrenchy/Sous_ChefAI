"""``make audio-check``: test the server side of voice, step by step, and say which step fails.

    cd backend && uv run python -m app.voice.audio_check [--wav out.wav]

1. Python packages (faster-whisper, Piper, onnxruntime) import.
2. Models: the Whisper model and the assistant's Piper voice are downloaded.
3. TTS: the assistant's voice synthesizes a test sentence (not silent, plausible length).
4. STT: Whisper transcribes a test phrase (spoken by a test voice, or by the assistant's voice).
5. WebSocket: a real ``/ws/voice`` session in-process: hello → welcome, a typed command →
   spoken reply (TTS frames), the test phrase as microphone frames → transcript.

The microphone, the speaker and browser playback can only be tested in the browser: open
Settings → Voice → Test audio (``/audio-check``). ``--wav`` saves the test sentence so you can play
it with your computer's own player.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from app.voice.config import VoiceSettings
from app.voice.readiness import stt_status, tts_status

TEST_SENTENCE = "Testing, one, two, three. Your kitchen assistant can talk."
TEST_PHRASE = "what's next"
RATE = 16000


@dataclass
class Step:
    """One check."""

    name: str
    status: str = "skip"  # pass | fail | skip
    detail: str = ""
    fix: str = ""


@dataclass
class Report:
    """All checks, in order."""

    steps: list[Step] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(s.status != "fail" for s in self.steps)

    def add(self, name: str) -> Step:
        s = Step(name)
        self.steps.append(s)
        return s


def _run(step: Step, fn: Callable[[], str]) -> bool:
    try:
        step.detail = fn()
        step.status = "pass"
    except Exception as e:  # each step reports its own failure
        step.status = "fail"
        step.detail = f"{type(e).__name__}: {e}"[:300]
    return step.status == "pass"


def check_packages() -> str:
    """The voice packages import."""
    missing = []
    for mod in ("faster_whisper", "piper", "onnxruntime"):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    if missing:
        raise RuntimeError(f"missing Python packages: {', '.join(missing)}")
    return "faster-whisper, Piper and onnxruntime import."


def synth(text: str, voice: str) -> tuple[np.ndarray[Any, Any], int]:
    """Text to audio with Piper."""
    from app.voice.tts.piper_local import PiperTTS

    a = PiperTTS().synthesize_sync(text, voice, 1.0)
    return np.asarray(a.samples, dtype=np.float32), int(a.sample_rate)


def to_16k(x: np.ndarray[Any, Any], rate: int) -> np.ndarray[Any, Any]:
    """Resample for the mic path."""
    from app.voice.audio import resample

    return np.asarray(resample(x, rate, RATE), dtype=np.float32)


def check_tts(s: VoiceSettings, wav: Path | None) -> str:
    """The assistant's voice speaks."""
    x, rate = synth(TEST_SENTENCE, s.voice)
    dur = len(x) / rate
    rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2))) if len(x) else 0.0
    if dur < 1.0 or rms < 1e-3:
        raise RuntimeError(f"synthesized audio is silent or too short ({dur:.1f} s, rms {rms:.4f})")
    if wav is not None:
        from app.voice.audio import write_wav

        write_wav(wav, x, rate)
    saved = f" Saved to {wav}." if wav else ""
    return f"{dur:.1f} s of speech at {rate} Hz.{saved}"


def test_phrase(s: VoiceSettings) -> np.ndarray[Any, Any]:
    """The test phrase at 16 kHz, from a test-only voice if present (else the assistant)."""
    from app.voice.models import have_piper

    voice = "en_US-ryan-medium" if have_piper("en_US-ryan-medium") else s.voice
    x, rate = synth(TEST_PHRASE, voice)
    return to_16k(x, rate)


def check_stt(s: VoiceSettings, speech: np.ndarray[Any, Any]) -> str:
    """Whisper hears the test phrase."""
    import asyncio

    from app.voice.stt.base import SttContext
    from app.voice.stt.factory import make_stt

    stt = make_stt(s)
    t0 = time.perf_counter()
    tr = asyncio.run(stt.transcribe(speech, SttContext()))
    ms = (time.perf_counter() - t0) * 1000
    heard = (tr.text or "").strip()
    if "next" not in heard.lower():
        raise RuntimeError(f"expected {TEST_PHRASE!r}, heard {heard!r}")
    return f"heard {heard!r} in {ms:.0f} ms (includes loading the model)."


def check_websocket(speech: np.ndarray[Any, Any] | None) -> str:
    """A real /ws/voice session: welcome, spoken reply, transcript."""
    from fastapi.testclient import TestClient

    from app.api.main import create_app
    from app.config import Settings
    from app.voice.protocol import FRAME_SAMPLES, FrameKind, decode_frame, encode_frame

    with tempfile.TemporaryDirectory() as d:
        app = create_app(
            serve_frontend=False,
            settings=Settings(database_url=f"sqlite:///{d}/a.db", seed=False, jwt_secret="x" * 40),
        )
        got: dict[str, Any] = {"types": [], "tts_bytes": 0, "errors": [], "transcripts": []}
        with TestClient(app) as c, c.websocket_connect("/ws/voice?recipe=pancakes") as ws:

            def reader() -> None:
                with contextlib.suppress(Exception):
                    while True:
                        m = ws.receive()
                        if m.get("type") == "websocket.close":
                            return
                        if m.get("text"):
                            j = json.loads(m["text"])
                            got["types"].append(j["type"])
                            if j["type"] == "error":
                                got["errors"].append(j.get("message", j.get("code")))
                            if j["type"] == "transcript":
                                got["transcripts"].append(j.get("text", ""))
                        elif m.get("bytes"):
                            f = decode_frame(m["bytes"])
                            if f.kind is FrameKind.TTS_PCM:
                                got["tts_bytes"] += len(f.payload)

            threading.Thread(target=reader, daemon=True).start()
            ws.send_text(json.dumps({"type": "hello", "client": "audio-check"}))
            if not _wait(lambda: "welcome" in got["types"], 5):
                raise RuntimeError("no welcome within 5 s after hello")
            ws.send_text(json.dumps({"type": "text", "text": "repeat"}))
            if not _wait(lambda: got["tts_bytes"] > 0 or got["errors"], 20):
                raise RuntimeError("no spoken reply within 20 s of a typed command")
            if got["errors"]:
                raise RuntimeError(got["errors"][0])
            parts = [f"welcome ok; spoken reply {got['tts_bytes'] // 1024} KB of audio"]
            if speech is not None:
                pcm = (np.concatenate([np.zeros(8000), speech, np.zeros(16000)]) * 32767).astype(
                    "<i2"
                )
                for seq, i in enumerate(range(0, len(pcm) - FRAME_SAMPLES, FRAME_SAMPLES)):
                    ws.send_bytes(
                        encode_frame(
                            FrameKind.MIC_PCM, seq, seq * 20, pcm[i : i + FRAME_SAMPLES].tobytes()
                        )
                    )
                    time.sleep(0.005)
                if not _wait(lambda: len(got["transcripts"]) > 1 or got["errors"], 30):
                    raise RuntimeError("the server didn't transcribe the microphone frames")
                if got["errors"]:
                    raise RuntimeError(got["errors"][0])
                parts.append(f"heard {got['transcripts'][-1]!r} from microphone frames")
            ws.close()
        return "; ".join(parts) + "."


def _wait(cond: Callable[[], Any], timeout_s: float) -> bool:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return bool(cond())


def run(wav: Path | None = None, settings: VoiceSettings | None = None) -> Report:
    """All checks; later steps are skipped when an earlier one they need failed."""
    s = settings or VoiceSettings.from_env()
    r = Report()
    pkgs = _run(r.add("Python packages"), check_packages)

    models = r.add("Voice models")
    st, tt = stt_status(s), tts_status(s)
    bad = [c for c in (st, tt) if not c.ok]
    models.status = "fail" if bad else "pass"
    models.detail = " ".join(c.detail for c in (st, tt))
    models.fix = bad[0].fix if bad else ""

    tts = r.add("Speech synthesis (TTS)")
    tts_ok = False
    if pkgs and tt.ok:
        tts_ok = _run(tts, lambda: check_tts(s, wav))
    else:
        tts.detail = "skipped: needs the packages and the voice model"

    stt = r.add("Speech recognition (STT)")
    speech = None
    if pkgs and st.ok and tts_ok:
        try:
            speech = test_phrase(s)
        except Exception as e:  # pragma: no cover - TTS already passed
            stt.detail = f"couldn't make test speech: {e}"
        if speech is not None:
            _run(stt, lambda: check_stt(s, speech))
    else:
        stt.detail = "skipped: needs the Whisper model, and TTS to speak the test phrase"

    ws = r.add("WebSocket round trip")
    if pkgs and tt.ok:
        _run(ws, lambda: check_websocket(speech if stt.status == "pass" else None))
    else:
        ws.detail = "skipped: needs the voice model"
    for step in r.steps:
        if step.status == "fail" and not step.fix:
            step.fix = _fix_for(step)
    return r


def _fix_for(step: Step) -> str:
    if step.name == "Python packages":
        return "Run `make setup` (installs the backend packages)."
    if "isn't installed" in step.detail or "not downloaded" in step.detail:
        return "Run `make models`, then restart the app."
    if step.name.startswith("Speech recognition"):
        return "Check the model download (`make models`); speak clearly in the browser check."
    return "See the detail above; `make models` and `make setup` fix most problems."


def render(r: Report) -> str:
    """The report as text."""
    mark = {"pass": "PASS", "fail": "FAIL", "skip": "SKIP"}
    lines = ["Audio check (server side)", ""]
    for i, s in enumerate(r.steps, 1):
        lines.append(f"{i}. [{mark[s.status]}] {s.name}: {s.detail}")
        if s.fix:
            lines.append(f"   Fix: {s.fix}")
    lines += [
        "",
        "Server side OK." if r.ok else "Something failed: fix the first FAIL above and run again.",
        "Microphone, speaker and playback are tested in the browser: Settings → Voice →",
        "Test audio (or open /audio-check while the app is running).",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Entry point: exit code 1 if any step failed."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--wav", type=Path, help="save the test sentence here (play it yourself)")
    args = ap.parse_args(argv)
    r = run(args.wav)
    print(render(r))
    return 0 if r.ok else 1


if __name__ == "__main__":
    sys.exit(main())
