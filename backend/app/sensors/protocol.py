"""Parser for the scale's serial protocol (``docs/scale_protocol.md``, version 1).

Pure functions: one line of firmware output in, one typed message out. The C++ side lives in
``firmware/lib/scale_core/scale_core.h``; ``data/fixtures/scale/firmware_lines.txt`` is a shared
test vector printed by the native test binary and parsed here.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

PROTOCOL_VERSION = 1
BAUD = 115200
COMMANDS = ("TARE", "GET_CAL", "RESET_CAL", "PING")
#: A line longer than this is garbage (line noise at the wrong baud rate, a boot log).
MAX_LINE = 256


@dataclass(frozen=True)
class Reading:
    """A weight sample. ``grams`` is None when uncalibrated or saturated."""

    device_t: int
    grams: float | None
    raw: int
    stable: bool
    saturated: bool = False
    uncalibrated: bool = False
    implausible: bool = False
    recovered: bool = False


@dataclass(frozen=True)
class Hello:
    """Boot banner."""

    fw: str
    proto: int
    sps: int
    calibrated: bool


@dataclass(frozen=True)
class Ack:
    """Reply to a command."""

    command: str
    ok: bool
    err: str | None = None
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DeviceError:
    """An error the firmware reports outside a reply (e.g. ``HX711_NOT_FOUND``)."""

    code: str


@dataclass(frozen=True)
class Garbage:
    """A line that is not protocol JSON (boot ROM output, wrong baud rate)."""

    line: str


Message = Reading | Hello | Ack | DeviceError | Garbage


def parse_line(line: str | bytes) -> Message:
    """Parse one line of firmware output. Never raises."""
    if isinstance(line, bytes):
        line = line.decode("utf-8", errors="replace")
    s = line.strip()
    if not s.startswith("{") or len(s) > MAX_LINE:
        return Garbage(s[:80])
    try:
        d = json.loads(s)
    except ValueError:
        return Garbage(s[:80])
    if not isinstance(d, dict):
        return Garbage(s[:80])
    try:
        if "ack" in d:
            extra = {k: v for k, v in d.items() if k not in ("ack", "ok", "err")}
            return Ack(str(d["ack"]), bool(d["ok"]), d.get("err"), extra)
        if "hello" in d:
            return Hello(str(d["fw"]), int(d["proto"]), int(d["sps"]), bool(d["cal"]))
        if "err" in d:
            return DeviceError(str(d["err"]))
        if "raw" in d and "t" in d:
            g = d.get("g")
            return Reading(
                device_t=int(d["t"]),
                grams=None if g is None else float(g),
                raw=int(d["raw"]),
                stable=bool(d.get("stable", False)),
                saturated=bool(d.get("sat", False)),
                uncalibrated=bool(d.get("uncal", False)),
                implausible=bool(d.get("implausible", False)),
                recovered=bool(d.get("recovered", False)),
            )
    except (KeyError, TypeError, ValueError):
        pass
    return Garbage(s[:80])


def cal_command(grams: float) -> str:
    """The calibration command for a known weight."""
    if not 10 <= grams <= 20000:
        raise ValueError("calibration weight must be 10-20000 g")
    return f"CAL:{grams:g}"
