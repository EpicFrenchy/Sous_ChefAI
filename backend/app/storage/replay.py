"""Deterministic replay: feed a log's events into a fresh engine and compare actions.

Replay drives the *pure engine* directly, not the runtime. The log already contains every
TimerFired and sensor event the engine saw, so re-running timers or sensors would duplicate them.
A FakeClock is advanced to each event's timestamp; replay fails if timestamps go backwards.

``python -m app.storage.replay session.jsonl`` prints OK or the first divergence.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

from app.domain.actions import ACTION_ADAPTER, Action
from app.engine.machine import initial_state, step
from app.engine.state import EngineState
from app.events.clock import FakeClock
from app.storage.session_log import SessionLog, read_log


@dataclass(frozen=True)
class Divergence:
    """First point where replayed actions differ from the log."""

    seq: int
    event_type: str
    expected: list[Action]
    got: list[Action]

    def describe(self) -> str:
        """Human-readable explanation."""
        exp = [ACTION_ADAPTER.dump_python(a, mode="json") for a in self.expected]
        got = [ACTION_ADAPTER.dump_python(a, mode="json") for a in self.got]
        return f"seq {self.seq} ({self.event_type}):\n  logged:   {exp}\n  replayed: {got}"


@dataclass(frozen=True)
class ReplayResult:
    """Outcome of a replay."""

    final_state: EngineState
    actions: list[list[Action]]
    divergence: Divergence | None

    @property
    def identical(self) -> bool:
        """True if every action group matched."""
        return self.divergence is None


def replay(log: SessionLog) -> ReplayResult:
    """Replay ``log`` through a fresh engine."""
    clock = FakeClock(start=0.0)
    state = initial_state(log.recipe, log.config)
    produced: list[list[Action]] = []
    divergence: Divergence | None = None
    for seq, (event, expected) in enumerate(zip(log.events, log.actions, strict=True), 1):
        if event.ts_mono < clock.monotonic():
            raise ValueError(f"seq {seq}: timestamp goes backwards ({event.ts_mono})")
        clock.advance_to(event.ts_mono)
        state, actions = step(state, event)
        produced.append(actions)
        if divergence is None and actions != expected:
            divergence = Divergence(seq, event.type, expected, actions)
    return ReplayResult(state, produced, divergence)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    ap = argparse.ArgumentParser(description="Replay a JSONL session log")
    ap.add_argument("log", type=Path)
    args = ap.parse_args(argv)
    log = read_log(args.log)
    res = replay(log)
    if res.identical:
        n = sum(len(a) for a in res.actions)
        print(f"OK: {len(log.events)} events, {n} actions replayed identically")
        return 0
    assert res.divergence is not None
    print("DIVERGED at " + res.divergence.describe())
    return 1


if __name__ == "__main__":
    sys.exit(main())
