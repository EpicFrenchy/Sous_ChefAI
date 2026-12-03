"""Run scenarios and check expectations."""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from app.domain.actions import EndSession, LogNote, ShowStep, Speak, SpeechPriority
from app.domain.events import EVENT_ADAPTER
from app.engine.config import EngineConfig
from app.recipes.loader import find_recipe, load_recipe
from app.runtime import Recorder, TraceItem
from app.scenarios.dsl import Expectation, Scenario, load_scenario
from app.scenarios.simulation import Simulation
from app.sensors.weight_tracker import TrackerParams
from app.voice.audio import read_wav, resample

if TYPE_CHECKING:
    from app.voice.stt.whisper_local import FasterWhisperSTT

_WHISPER: list[FasterWhisperSTT] = []


def _whisper() -> FasterWhisperSTT:
    """One shared faster-whisper model for all audio scenarios in a process."""
    from app.voice.stt.whisper_local import FasterWhisperSTT

    if not _WHISPER:
        _WHISPER.append(FasterWhisperSTT("base.en"))
    return _WHISPER[0]


@dataclass
class ScenarioResult:
    """Outcome of one scenario run."""

    name: str
    failures: list[str] = field(default_factory=list)
    trace: list[TraceItem] = field(default_factory=list)
    speech_lines: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        """True if every expectation held."""
        return not self.failures


def build_simulation(
    sc: Scenario, recorder: Recorder | None = None, signals: bool = False
) -> Simulation:
    """Create a Simulation for ``sc`` and load its timeline into the simulators."""
    recipe = load_recipe(find_recipe(sc.recipe))
    config = scenario_config(sc)
    sim = Simulation(
        recipe,
        seed=sc.seed,
        tick=sc.tick,
        config=config,
        scale=sc.scale,
        containers=sc.containers,
        recorder=recorder,
        tracker_params=TrackerParams.for_hx711() if sc.tracker == "hx711" else None,
        signals=signals,
    )
    if any(e.say_audio or e.audio for e in sc.timeline):
        from app.voice.harness import UserVoice

        offline = sim.enable_audio_voice(_whisper().transcribe_sync)
        user = UserVoice() if any(e.say_audio for e in sc.timeline) else None
    for e in sorted(sc.timeline, key=lambda x: x.at):
        if e.say_audio is not None:
            assert user is not None
            offline.mic.add(e.at, user.say(e.say_audio))
        elif e.audio is not None:
            x, rate = read_wav(Path(e.audio))
            offline.mic.add(e.at, resample(x, rate, 16000))
        elif e.voice is not None:
            sim.say(e.at, e.voice)
        elif e.show_tag is not None:
            sim.camera.show(e.show_tag, e.at, e.show_for)
        elif e.pour is not None:
            sim.scale.pour(e.at, e.pour.grams, e.pour.rate)
        elif e.remove is not None:
            sim.scale.remove(e.at, e.remove.grams, e.remove.rate)
        elif e.lift:
            sim.scale.lift(e.at)
        elif e.replace:
            sim.scale.replace(e.at)
        elif e.disconnect is not None:
            sim.scale.disconnect(e.at, e.disconnect if math.isfinite(e.disconnect) else math.inf)
        elif e.bump is not None:
            sim.scale.bump(e.at, e.bump)
        elif e.spike:
            sim.scale.spike(e.at)
        elif e.mix is not None:
            sim.camera.mix(e.at, e.mix.duration, e.mix.converge_tau)
        elif e.camera_lost is not None:
            sim.camera.lose(e.at, e.camera_lost)
        elif e.event is not None:
            sim.inject(e.at, EVENT_ADAPTER.validate_python({"source": "sim", **e.event}))
    return sim


def scenario_config(sc: Scenario) -> EngineConfig:
    """The engine config for a scenario: simulated vision (the whole kitchen is simulated)
    unless the scenario sets ``vision_mode`` (for example manual)."""
    return EngineConfig.model_validate({"vision_mode": "simulated", **sc.config})


def _matches(exp: Expectation, item: TraceItem) -> bool:
    a = item.action
    if exp.by is not None and item.t > exp.by + 1e-9:
        return False
    if exp.after is not None and item.t < exp.after - 1e-9:
        return False
    if exp.speak is not None:
        if not isinstance(a, Speak) or exp.speak not in a.text:
            return False
        return exp.priority is None or a.priority is SpeechPriority[exp.priority.upper()]
    if exp.step is not None:
        return isinstance(a, ShowStep) and a.step_id == exp.step
    if exp.note is not None:
        return isinstance(a, LogNote) and a.code == exp.note
    if exp.action is not None:
        return a.type == exp.action
    if exp.ended is not None:
        return isinstance(a, EndSession) and a.reason == exp.ended
    return False  # pragma: no cover


def _describe(exp: Expectation) -> str:
    return ", ".join(f"{k}={v!r}" for k, v in exp.model_dump(exclude_none=True).items())


def check(sc: Scenario, trace: list[TraceItem]) -> list[str]:
    """Return a list of failed expectations (empty = pass)."""
    failures: list[str] = []
    pos = 0
    for exp in sc.expect:
        if exp.ordered:
            for i in range(pos, len(trace)):
                if _matches(exp, trace[i]):
                    pos = i + 1
                    break
            else:
                where = f"t={trace[pos - 1].t:.1f}s" if pos else "start"
                failures.append(f"expected [{_describe(exp)}] after {where}")
        elif exp.no_speak is not None:
            hits = [
                i for i in trace if isinstance(i.action, Speak) and exp.no_speak in i.action.text
            ]
            if hits:
                failures.append(f"unexpected speech {exp.no_speak!r} at t={hits[0].t:.1f}s")
        elif exp.count is not None:
            n = sum(
                1 for i in trace if isinstance(i.action, Speak) and exp.count.speak in i.action.text
            )
            if n != exp.count.n:
                failures.append(f"expected {exp.count.n}x {exp.count.speak!r}, got {n}")
    return failures


async def run_scenario_async(
    sc: Scenario, recorder: Recorder | None = None, signals: bool = False
) -> ScenarioResult:
    """Run a scenario to completion (``signals``: also log sensor signals to the recorder)."""
    sim = build_simulation(sc, recorder, signals)
    async with sim:
        await sim.run_until(sc.duration)
    trace = sim.runtime.trace
    return ScenarioResult(sc.name, check(sc, trace), trace, sim.speech.lines)


def run_scenario(
    sc: Scenario | Path, recorder: Recorder | None = None, signals: bool = False
) -> ScenarioResult:
    """Synchronous wrapper."""
    scenario = load_scenario(sc) if isinstance(sc, Path) else sc
    return asyncio.run(run_scenario_async(scenario, recorder, signals))


def format_trace(result: ScenarioResult) -> str:
    """Human-readable trace of a run."""
    lines = []
    for item in result.trace:
        a = item.action
        if isinstance(a, Speak):
            desc = f"SPEAK[{a.priority.name}] {a.text}"
        elif isinstance(a, ShowStep):
            desc = f"STEP {a.order}/{a.total_steps} {a.step_id}"
        elif isinstance(a, LogNote):
            desc = f"NOTE {a.code} {a.data}"
        else:
            desc = a.type.upper()
        lines.append(f"{item.t:7.1f}s  {desc}")
    return "\n".join(lines)
