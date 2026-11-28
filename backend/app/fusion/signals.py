"""Downsampled sensor signals for the session log (schema v3 ``signal`` lines).

Rates (documented in ``docs/engine_rules.md`` § Sensor fusion):

| Signal | Rate | Content |
|---|---|---|
| ``scale_raw`` | every reading (≤ 20 Hz) | host time, grams, raw counts, saturated, fault |
| ``scale_filtered`` | 5 Hz | filtered gross, net, stable, pour rate, ETA, target |
| ``scale_status`` | on change | connected / disconnected |
| ``marker_frame`` | every processed frame while a container is expected | primary marker id |
| ``markers`` | on change, plus 1 Hz while any are visible | ids, pixel sizes, presented id |
| ``mixing`` | 2 Hz while armed | features and the detector state |
| ``camera`` | on change | lost / restored, pipeline stats |
| ``fusion`` | when a race rule fires | which rule, and what it did |

``scale_raw`` and ``marker_frame`` are complete enough for ``replay --signals`` to re-derive the
weight and container events. Camera frames themselves are never logged.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

RATES_HZ: dict[str, float | None] = {
    "scale_raw": None,  # every sample
    "scale_filtered": 5.0,
    "marker_frame": None,
    "markers": 1.0,
    "mixing": 2.0,
}


class SignalSink(Protocol):
    """Where signal lines go (``SessionLogWriter.record_signal``)."""

    def record_signal(self, t: float, name: str, data: dict[str, Any]) -> None:
        """Write one signal line."""


class SignalLogger:
    """Applies the per-signal rate limits and change detection."""

    def __init__(
        self, sink: SignalSink | Callable[[float, str, dict[str, Any]], None] | None
    ) -> None:
        if sink is None:
            self._emit: Callable[[float, str, dict[str, Any]], None] | None = None
        elif callable(sink):
            self._emit = sink
        else:
            self._emit = sink.record_signal
        self._last_t: dict[str, float] = {}
        self._last_key: dict[str, Any] = {}
        self.counts: dict[str, int] = {}

    @property
    def enabled(self) -> bool:
        """Whether anything is recorded."""
        return self._emit is not None

    def log(self, t: float, name: str, data: dict[str, Any], change_key: Any = None) -> bool:
        """Record ``data`` if due by rate, or if ``change_key`` changed. Returns True if written."""
        if self._emit is None:
            return False
        rate = RATES_HZ.get(name)
        changed = change_key is not None and self._last_key.get(name) != change_key
        last = self._last_t.get(name)
        due = rate is None or last is None or t - last >= 1.0 / rate - 1e-9
        if not (due or changed):
            return False
        if change_key is not None:
            self._last_key[name] = change_key
        self._last_t[name] = t
        self.counts[name] = self.counts.get(name, 0) + 1
        self._emit(t, name, data)
        return True

    def on_change(self, t: float, name: str, data: dict[str, Any], key: Any) -> bool:
        """Record only when ``key`` changes."""
        if self._emit is None or self._last_key.get(name, object()) == key:
            return False
        self._last_key[name] = key
        self.counts[name] = self.counts.get(name, 0) + 1
        self._emit(t, name, data)
        return True
