"""Terminal dev console: ``python -m app.console --recipe pancakes``.

Typed text is the voice channel (it goes through the same intent parser as speech would).
Lines starting with ``:`` drive the simulated kitchen; simulated time advances automatically by
each command's natural duration, or explicitly with ``:wait``. Everything the assistant would say
is printed. ``--script FILE`` runs commands from a file (one per line, ``#`` comments).
``--log FILE`` writes a JSONL session log that ``python -m app.storage.replay`` can replay.
"""

from __future__ import annotations

import argparse
import asyncio
import shlex
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from app.domain.actions import (
    Action,
    EndSession,
    ExpectContainer,
    LogNote,
    ShowStep,
    Speak,
    StartWeightTracking,
)
from app.domain.events import SessionStarted
from app.domain.recipe import Recipe
from app.engine.config import EngineConfig
from app.recipes.loader import find_recipe, load_recipe
from app.scenarios.simulation import Simulation
from app.storage.session_log import SessionLogWriter
from app.voice.intents import to_command

HELP = """\
Say anything to talk to the assistant (e.g. "repeat", "skip", "how much time is left?").
Kitchen commands:
  :show [tag|name]     hold a tagged container up to the camera (default: the expected one)
  :pour GRAMS [RATE]   pour into the bowl (default 25 g/s)
  :fill                pour exactly what the current weight step still needs
  :remove GRAMS        spoon some out
  :lift / :replace     take the bowl off the scale / put it back
  :disconnect [SECS]   unplug the scale (default 10 s)
  :spike / :bump G     ADC saturation spike / lean on the bowl with G grams
  :mix [SECS] [noisy]  mix for SECS (default 25); 'noisy' = camera never sees it settle
  :wait SECS           let time pass (timers keep running)
  :status              current step, timers and scale reading
  :help  :quit"""


class Console:
    """Drives a Simulation from text commands."""

    def __init__(self, sim: Simulation, out: TextIO = sys.stdout) -> None:
        self.sim = sim
        self.out = out
        self.expected_tag: int | None = None
        self.target: float | None = None
        self.ended = False
        self.audio: Any = None  # UserVoice when --audio is on
        sim.runtime.listeners.append(self._on_action)  # keep the fusion hub's hook

    def _print(self, text: str) -> None:
        self.out.write(text + "\n")
        self.out.flush()

    def _on_action(self, t: float, a: Action) -> None:
        if isinstance(a, Speak):
            self._print(f"[{t:7.1f}s] 🔊 {a.priority.name.lower():<11} {a.text}")
        elif isinstance(a, ShowStep):
            self._print(f"[{t:7.1f}s] 📋 Step {a.order}/{a.total_steps}: {a.instruction_text}")
            self.expected_tag = None
            self.target = None
        elif isinstance(a, ExpectContainer):
            self.expected_tag = a.tag_id
        elif isinstance(a, StartWeightTracking):
            self.target = a.target_grams
        elif isinstance(a, LogNote):
            self._print(f"[{t:7.1f}s] 📝 {a.code}: {a.message}")
        elif isinstance(a, EndSession):
            self._print(f"[{t:7.1f}s] ✅ session ended ({a.reason})")
            self.ended = True

    async def wait(self, seconds: float) -> None:
        """Advance simulated time."""
        await self.sim.run_until(self.sim.now + seconds, stop_on_end=False)

    def _resolve_tag(self, arg: str | None) -> int | None:
        if arg is None:
            return self.expected_tag
        if arg.isdigit():
            return int(arg)
        for ing in self.sim.recipe.ingredients:
            if ing.container_tag_id is not None and arg.lower() in ing.name.lower():
                return ing.container_tag_id
        return None

    async def _audio_line(self, line: str) -> bool:
        """Voice-only input: speech into the simulated mic, through VAD/STT/intent."""
        assert self.audio is not None and self.sim.voice_audio is not None
        if line.startswith("@"):
            from app.voice.audio import read_wav, resample

            x, rate = read_wav(Path(line[1:].strip()))
            x = resample(x, rate, 16000)
        else:
            x = self.audio.say(line[4:].strip())
        n = len(self.sim.voice_audio.transcripts)
        self.sim.voice_audio.mic.add(self.sim.now + 0.1, x)
        await self.wait(len(x) / 16000 + 1.2)  # speech + endpointing silence
        for heard in self.sim.voice_audio.transcripts[n:]:
            self._print(f"   🎙 heard: {heard!r}")
        return True

    async def handle(self, line: str) -> bool:
        """Process one input line. Returns False to quit."""
        line = line.strip()
        if not line or line.startswith("#"):
            return True
        if self.audio is not None and (line.lower().startswith("say:") or line.startswith("@")):
            return await self._audio_line(line)
        if not line.startswith(":"):
            await self.sim.post_now(to_command(line))
            # Speaking takes time; this also keeps consecutive commands outside the engine's
            # duplicate-voice debounce window (1 s), as real speech would be.
            await self.wait(1.5)
            return True
        parts = shlex.split(line[1:])
        cmd, args = parts[0].lower(), parts[1:]
        now = self.sim.now
        scale = self.sim.scale
        try:
            if cmd in ("quit", "exit", "q"):
                return False
            if cmd == "help":
                self._print(HELP)
            elif cmd == "show":
                tag = self._resolve_tag(args[0] if args else None)
                if tag is None:
                    self._print("   (no container to show: give a tag id or ingredient name)")
                else:
                    self.sim.camera.show(tag, now, 1.0)
                    await self.wait(1.5)
            elif cmd in ("pour", "fill"):
                if cmd == "fill":
                    net = self.sim.tracker.net or 0.0
                    if self.target is None:
                        self._print("   (no weight step is tracking right now)")
                        return True
                    grams, rate = max(0.0, self.target - net), 25.0
                else:
                    grams = float(args[0])
                    rate = float(args[1]) if len(args) > 1 else 25.0
                scale.pour(now, grams, rate)
                await self.wait(grams / rate + 1.5)
            elif cmd == "remove":
                scale.remove(now, float(args[0]), 10.0)
                await self.wait(float(args[0]) / 10.0 + 1.5)
            elif cmd == "lift":
                scale.lift(now)
                await self.wait(1.0)
            elif cmd == "replace":
                scale.replace(now)
                await self.wait(1.5)
            elif cmd == "disconnect":
                secs = float(args[0]) if args else 10.0
                scale.disconnect(now, secs)
                await self.wait(1.0)
            elif cmd == "spike":
                scale.spike(now)
                await self.wait(0.5)
            elif cmd == "bump":
                scale.bump(now, float(args[0]))
                await self.wait(1.0)
            elif cmd == "mix":
                secs = float(args[0]) if args else 25.0
                noisy = len(args) > 1 and args[1] == "noisy"
                self.sim.camera.mix(now, secs, None if noisy else 3.0)
                await self.wait(secs + 0.5)
            elif cmd == "wait":
                await self.wait(float(args[0]))
            elif cmd == "status":
                self._status()
            else:
                self._print(f"   unknown command :{cmd} (try :help)")
        except (IndexError, ValueError) as e:
            self._print(f"   bad arguments for :{cmd} ({e}); try :help")
        return True

    def _status(self) -> None:
        s = self.sim.runtime.state
        self._print(
            f"   step {s.step.order}/{len(s.recipe.steps)} '{s.step.id}' status={s.status.value}"
        )
        if s.hold:
            self._print(f"   on hold: {s.hold}")
        for t in s.user_visible_timers():
            paused = " (paused)" if t.paused_remaining is not None else ""
            self._print(f"   timer {t.label}: {t.remaining(self.sim.now):.0f}s left{paused}")
        net = self.sim.tracker.net
        if net is not None:
            self._print(
                f"   scale net {net:.1f} g"
                + (f" / target {self.target:g} g" if self.target else "")
            )


async def run_console(
    recipe: Recipe,
    lines: list[str] | None,
    *,
    out: TextIO = sys.stdout,
    log: TextIO | None = None,
    seed: int = 0,
    read_line: Callable[[], str] | None = None,
    audio: bool = False,
) -> Console:
    """Run a console session. ``lines`` = scripted input; otherwise read interactively."""
    config = EngineConfig(vision_mode="simulated")  # the console kitchen is simulated
    recorder = SessionLogWriter(log, recipe, config, meta={"source": "console"}) if log else None
    sim = Simulation(recipe, seed=seed, config=config, recorder=recorder, signals=log is not None)
    con = Console(sim, out)
    if audio:
        from app.scenarios.runner import _whisper
        from app.voice.harness import UserVoice

        sim.enable_audio_voice(_whisper().transcribe_sync)
        con.audio = UserVoice()
    async with sim:
        con._print(f"🍳 {recipe.title}: {len(recipe.steps)} steps. Type :help for commands.")
        await sim.post_now(SessionStarted(source="user", recipe_id=recipe.id))
        if lines is not None:
            for line in lines:
                if line.strip() and not line.strip().startswith("#"):
                    con._print(f"> {line.strip()}")
                if not await con.handle(line):
                    break
        else:
            reader = read_line or (lambda: input("> "))
            while True:
                try:
                    line = await asyncio.to_thread(reader)
                except EOFError:
                    break
                if not await con.handle(line):
                    break
    return con


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    ap = argparse.ArgumentParser(description="Sous Chef AI terminal console")
    ap.add_argument("--recipe", default="pancakes", help="recipe name in data/recipes or a path")
    ap.add_argument("--script", type=Path, help="run commands from a file instead of stdin")
    ap.add_argument("--log", type=Path, help="write a JSONL session log here")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument(
        "--audio",
        action="store_true",
        help="voice-only: 'say: text' lines (TTS test voice) and '@file.wav' lines go through "
        "the real VAD/STT/intent pipeline (needs `make models`)",
    )
    args = ap.parse_args(argv)
    recipe = load_recipe(find_recipe(args.recipe))
    lines = args.script.read_text().splitlines() if args.script else None
    log = args.log.open("w") if args.log else None
    try:
        con = asyncio.run(run_console(recipe, lines, log=log, seed=args.seed, audio=args.audio))
    finally:
        if log:
            log.close()
    return 0 if (con.ended or lines is None) else 1


if __name__ == "__main__":
    sys.exit(main())
