"""JSONL session log (design decision 6).

Line types, in order:

1. ``{"kind": "header", "schema_version": 1, "recipe": {...}, "config": {...}, "meta": {...}}``.
   The full recipe and engine config are embedded so a log replays identically even if the
   recipe files change later.
2. ``{"kind": "event", "seq": n, "event": {...}}``: every event the engine consumed, in order.
3. ``{"kind": "actions", "seq": n, "actions": [...]}``: the actions produced for event ``n``.
4. ``{"kind": "signal", "seq": n, "t": host_seconds, "name": "...", "data": {...}}`` (v3):
   downsampled raw and derived sensor signals, interleaved; ``seq`` is the last event logged
   before it. Engine replay ignores them; ``replay --signals`` re-derives sensor events from
   them (rates and fields: ``app/fusion/signals.py``).

Keys are sorted and floats are written by ``json`` (round-trip exact), so the same session always
produces byte-identical logs.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from app.domain.actions import ACTION_ADAPTER, Action
from app.domain.events import EVENT_ADAPTER, Event, EventBase
from app.domain.recipe import Recipe
from app.engine.config import EngineConfig

#: v2: phrase variation (V5) changed engine output for the same input, so v1 logs no longer
#: replay identically and are rejected.
#: v3: sensor signal lines, and the H6/H7 engine rules (mixing time cue, camera lost, scale
#: paused mid-pour) change output, so v2 logs are rejected too.
#: v4: evidence-based ingredient events (IngredientConfirmed with evidence, WrongIngredientShown,
#: IngredientLost, IngredientCandidateSeen) replace the container events, and the vision mode
#: is in the config; v3 logs are rejected.
SCHEMA_VERSION = 4


class LogFormatError(ValueError):
    """The log is malformed or has an unsupported schema version."""


def _dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class SessionLogWriter:
    """Recorder that writes JSONL to a text stream (file or StringIO)."""

    def __init__(
        self,
        out: TextIO,
        recipe: Recipe,
        config: EngineConfig,
        meta: dict[str, Any] | None = None,
    ) -> None:
        self._out = out
        self._seq = 0
        header = {
            "kind": "header",
            "schema_version": SCHEMA_VERSION,
            "recipe": recipe.model_dump(mode="json"),
            "config": config.model_dump(mode="json"),
            "meta": meta or {},
        }
        self._write(header)

    def _write(self, obj: dict[str, Any]) -> None:
        self._out.write(_dumps(obj) + "\n")
        self._out.flush()

    def record_event(self, event: EventBase) -> None:
        """Log a consumed event."""
        self._seq += 1
        self._write({"kind": "event", "seq": self._seq, "event": event.model_dump(mode="json")})

    def record_signal(self, t: float, name: str, data: dict[str, Any]) -> None:
        """Log one sensor signal (see ``app/fusion/signals.py``)."""
        self._write({"kind": "signal", "seq": self._seq, "t": t, "name": name, "data": data})

    def record_actions(self, actions: list[Action]) -> None:
        """Log the actions produced for the last event."""
        dumped = [ACTION_ADAPTER.dump_python(a, mode="json") for a in actions]
        self._write({"kind": "actions", "seq": self._seq, "actions": dumped})


@dataclass
class SessionLog:
    """A parsed log."""

    schema_version: int
    recipe: Recipe
    config: EngineConfig
    meta: dict[str, Any]
    events: list[Event] = field(default_factory=list)
    actions: list[list[Action]] = field(default_factory=list)
    #: (after event seq, t, name, data)
    signals: list[tuple[int, float, str, dict[str, Any]]] = field(default_factory=list)


def _lines(text: str) -> Iterator[tuple[int, dict[str, Any]]]:
    for n, line in enumerate(text.splitlines(), 1):
        if line.strip():
            try:
                yield n, json.loads(line)
            except json.JSONDecodeError as e:
                raise LogFormatError(f"line {n}: invalid JSON ({e})") from e


def parse_log(text: str) -> SessionLog:
    """Parse JSONL text into a SessionLog, validating structure and schema version."""
    it = _lines(text)
    try:
        _, header = next(it)
    except StopIteration as e:
        raise LogFormatError("empty log") from e
    if header.get("kind") != "header":
        raise LogFormatError("first line must be the header")
    version = header.get("schema_version")
    if version != SCHEMA_VERSION:
        hints = {
            1: " (v1 logs predate phrase variation; re-record them)",
            2: " (v2 logs predate the sensor rules and signal lines; re-record them)",
            3: " (v3 logs predate evidence-based ingredient detection; re-record them)",
        }
        hint = hints.get(version, "") if isinstance(version, int) else ""
        raise LogFormatError(
            f"unsupported schema_version {version!r} (expected {SCHEMA_VERSION}){hint}"
        )
    log = SessionLog(
        schema_version=version,
        recipe=Recipe.model_validate(header["recipe"]),
        config=EngineConfig.model_validate(header["config"]),
        meta=header.get("meta", {}),
    )
    for n, obj in it:
        kind, seq = obj.get("kind"), obj.get("seq")
        if kind == "event":
            if seq != len(log.events) + 1:
                raise LogFormatError(f"line {n}: event seq {seq} out of order")
            log.events.append(EVENT_ADAPTER.validate_python(obj["event"]))
        elif kind == "actions":
            if seq != len(log.events) or len(log.actions) != seq - 1:
                raise LogFormatError(f"line {n}: actions seq {seq} does not follow its event")
            log.actions.append([ACTION_ADAPTER.validate_python(a) for a in obj["actions"]])
        elif kind == "signal":
            log.signals.append((int(seq or 0), float(obj["t"]), str(obj["name"]), obj["data"]))
        else:
            raise LogFormatError(f"line {n}: unknown kind {kind!r}")
    if len(log.actions) != len(log.events):
        raise LogFormatError("log ends with an event that has no actions line")
    return log


def read_log(path: Path) -> SessionLog:
    """Read and parse a log file."""
    return parse_log(path.read_text())
