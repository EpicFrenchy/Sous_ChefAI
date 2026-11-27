"""Asyncio typed pub/sub event bus.

Each subscription has its own bounded queue and worker task, so a slow or failing handler never
blocks or kills the others.

Overflow policy per event type (when a subscriber's queue is full):

=================  =====================================================================
Policy             Behavior
=================  =====================================================================
``NEVER_DROP``     Publisher awaits until there is room (backpressure). Used for safety
                   events (``TimerFired``, ``ScaleDisconnected``) and anything that changes
                   dialogue state (voice commands, container, target/overshoot, session).
``DROP_OLDEST``    Oldest queued event is discarded and counted. Only for superseded
                   high-rate telemetry: ``PourProgress``, ``WeightStable``,
                   ``MixingPlateau``. The newest reading is always the one that matters.
=================  =====================================================================

Any event whose class sets ``safety = True`` is ``NEVER_DROP`` regardless of the table.
Subscriber exceptions are caught, logged and counted on the subscription.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from app.domain.events import EventBase, MixingPlateau, PourProgress, WeightStable
from app.events.clock import Clock

log = logging.getLogger(__name__)

Handler = Callable[[Any], Awaitable[None] | None]


class OverflowPolicy(StrEnum):
    """What to do when a subscriber queue is full."""

    NEVER_DROP = "never_drop"
    DROP_OLDEST = "drop_oldest"


DROPPABLE: frozenset[type[EventBase]] = frozenset({PourProgress, WeightStable, MixingPlateau})


def policy_for(event: EventBase) -> OverflowPolicy:
    """Overflow policy for an event (safety events are never dropped)."""
    if type(event).safety:
        return OverflowPolicy.NEVER_DROP
    return OverflowPolicy.DROP_OLDEST if type(event) in DROPPABLE else OverflowPolicy.NEVER_DROP


@dataclass(eq=False)
class Subscription:
    """One subscriber: filter, handler, queue, and health counters."""

    event_types: tuple[type[EventBase], ...] | None
    handler: Handler
    name: str
    queue: asyncio.Queue[EventBase]
    dropped: int = 0
    errors: int = 0
    handled: int = 0
    task: asyncio.Task[None] | None = field(default=None, repr=False)

    def matches(self, event: EventBase) -> bool:
        """Whether this subscription wants ``event``."""
        return self.event_types is None or isinstance(event, self.event_types)


class EventBus:
    """Typed pub/sub with per-subscriber bounded queues."""

    def __init__(self, clock: Clock, maxsize: int = 256) -> None:
        self._clock = clock
        self._maxsize = maxsize
        self._subs: list[Subscription] = []
        self._running = False

    @property
    def subscriptions(self) -> list[Subscription]:
        """All current subscriptions (for health inspection)."""
        return list(self._subs)

    def subscribe(
        self,
        handler: Handler,
        *event_types: type[EventBase],
        name: str | None = None,
        maxsize: int | None = None,
    ) -> Subscription:
        """Subscribe ``handler`` to ``event_types`` (all events if none given)."""
        sub = Subscription(
            event_types=tuple(event_types) or None,
            handler=handler,
            name=name or str(getattr(handler, "__qualname__", "handler")),
            queue=asyncio.Queue(maxsize or self._maxsize),
        )
        self._subs.append(sub)
        if self._running:
            sub.task = asyncio.create_task(self._worker(sub))
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        """Remove a subscription and stop its worker."""
        if sub in self._subs:
            self._subs.remove(sub)
        if sub.task:
            sub.task.cancel()

    def stamp(self, event: EventBase) -> EventBase:
        """Fill in ``ts_mono``/``ts_wall`` from the clock if the event has none."""
        if event.ts_mono == 0.0 and event.ts_wall == 0.0:
            return event.model_copy(
                update={"ts_mono": self._clock.monotonic(), "ts_wall": self._clock.wall()}
            )
        return event

    async def publish(self, event: EventBase) -> EventBase:
        """Stamp and deliver ``event`` to every matching subscriber per its overflow policy."""
        event = self.stamp(event)
        policy = policy_for(event)
        for sub in list(self._subs):
            if not sub.matches(event):
                continue
            if policy is OverflowPolicy.DROP_OLDEST and sub.queue.full():
                try:
                    sub.queue.get_nowait()
                    sub.queue.task_done()
                    sub.dropped += 1
                except asyncio.QueueEmpty:  # pragma: no cover - raced empty
                    pass
                sub.queue.put_nowait(event)
            else:
                await sub.queue.put(event)
        return event

    async def _worker(self, sub: Subscription) -> None:
        while True:
            event = await sub.queue.get()
            try:
                result = sub.handler(event)
                if inspect.isawaitable(result):
                    await result
                sub.handled += 1
            except asyncio.CancelledError:
                raise
            except Exception:
                sub.errors += 1
                log.exception("subscriber %s failed on %s", sub.name, type(event).__name__)
            finally:
                sub.queue.task_done()

    async def start(self) -> None:
        """Start worker tasks for all subscriptions."""
        self._running = True
        for sub in self._subs:
            if sub.task is None:
                sub.task = asyncio.create_task(self._worker(sub))

    async def drain(self) -> None:
        """Wait until every subscriber has handled everything queued so far.

        Handlers may publish more events; this loops until all queues are quiet.
        """
        while True:
            await asyncio.gather(*(s.queue.join() for s in self._subs))
            await asyncio.sleep(0)
            if all(s.queue.empty() for s in self._subs):
                return

    async def stop(self) -> None:
        """Drain and stop all workers."""
        await self.drain()
        self._running = False
        for sub in self._subs:
            if sub.task:
                sub.task.cancel()
        await asyncio.gather(*(s.task for s in self._subs if s.task), return_exceptions=True)
        for sub in self._subs:
            sub.task = None
