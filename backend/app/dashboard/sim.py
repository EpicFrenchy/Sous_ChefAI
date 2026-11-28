"""Simulated dashboard session: a scenario (the cookie recipe by default) run on the simulators,
paced against real time, with a synthetic camera preview (markers when a container is held up,
a blending batter while mixing, the bowl ROI drawn on top).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import numpy as np

from app.dashboard.feed import DashboardFeed
from app.domain.events import SessionStarted
from app.fusion.signals import SignalLogger
from app.scenarios.dsl import load_scenario
from app.scenarios.runner import build_simulation
from app.vision.camera import Image
from app.vision.markers import ArucoDetector
from app.vision.markers_cli import draw_detections
from app.vision.mixing_features import BowlRoi, draw_overlay
from app.vision.mixing_synth import SynthMixer, SynthSpec
from app.vision.synthetic import MarkerPlacement, Scene, render

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SCENARIO = ROOT / "data" / "scenarios" / "16_cookies_end_to_end.yaml"
BOWL = BowlRoi(320, 240, 190)

Send = Callable[[dict[str, Any]], Awaitable[None]]


class SimDashboard:
    """Runs one simulated session and streams it to a dashboard."""

    def __init__(
        self,
        scenario: Path = DEFAULT_SCENARIO,
        speed: float = 4.0,
        snapshot_hz: float = 5.0,
        preview_hz: float = 2.0,
    ) -> None:
        self.sc = load_scenario(scenario)
        self.speed = speed
        self.feed = DashboardFeed()
        self.snapshot_every = 1.0 / snapshot_hz
        self.preview_every = 1.0 / preview_hz
        self.sim = build_simulation(self.sc)
        sim = self.sim
        sim.fusion.signals = SignalLogger(self.feed.on_signal)
        on_action = sim.runtime.on_action

        def tee(t: float, a: Any) -> None:
            if on_action:
                on_action(t, a)
            self.feed.on_action(t, a)

        sim.runtime.on_action = tee
        self._mixers: dict[float, SynthMixer] = {}
        self._detector = ArucoDetector()

    def preview_image(self, t: float) -> Image:
        """What the simulated camera would show at ``t``."""
        cam = self.sim.camera
        if not cam.available(t):
            return np.zeros((480, 640, 3), dtype=np.uint8)
        tags = sorted({s.tag_id for s in cam.tags if s.start <= t < s.start + s.duration})
        mixes = [m for m in cam.mixes if m.start <= t < m.start + m.duration]
        if tags:
            img = render(
                Scene(
                    markers=tuple(
                        MarkerPlacement(tag, (320 + 170 * k, 230), 120 / (1 + k), rotation_deg=8)
                        for k, tag in enumerate(tags)
                    ),
                    noise_std=3,
                )
            )
            dets = self._detector.detect(img)
            rec = self.sim.fusion.recognizer
            assert rec is not None
            return draw_detections(img, dets, rec.registry, rec.presented)
        if mixes:
            m = mixes[-1]
            mixer = self._mixers.get(m.start)
            if mixer is None:
                mixer = SynthMixer(SynthSpec("dash", tau_s=m.converge_tau or 30.0, start_s=m.start))
                self._mixers[m.start] = mixer
            return draw_overlay(mixer.frame(t), BOWL, None, "MIXING")
        img = SynthMixer(SynthSpec("idle", tau_s=1.0, start_s=1e9)).frame(0.0)
        return draw_overlay(img, BOWL, None)

    async def run(self, send: Send, until: float | None = None) -> None:
        """Run to the end of the scenario (or ``until`` seconds of sim time)."""
        sim = self.sim
        end = min(self.sc.duration, until) if until else self.sc.duration
        next_snap = next_prev = 0.0
        loop = asyncio.get_running_loop()
        async with sim:
            await sim.post_now(SessionStarted(source="user", recipe_id=sim.recipe.id))
            while sim.now + sim.tick <= end + 1e-9 and not sim.runtime.ended:
                await sim.step_tick()
                t = sim.now
                if t >= next_prev:
                    next_prev = t + self.preview_every
                    img = await loop.run_in_executor(None, self.preview_image, t)
                    self.feed.set_preview(t, img)
                    if (p := self.feed.preview()) is not None:
                        await send(p)
                if t >= next_snap:
                    next_snap = t + self.snapshot_every
                    await send(self.feed.snapshot(t, sim.runtime.state))
                if self.speed > 0:
                    await asyncio.sleep(sim.tick / self.speed)
        await send(self.feed.snapshot(sim.now, sim.runtime.state))
        await send({"type": "ended"})
