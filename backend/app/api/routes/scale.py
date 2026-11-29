"""``/api/scale``: device commands for the setup check and the calibration wizard.

``tare`` zeroes the empty platform and ``calibrate`` stores a known weight, both saved on the
device (the per-step tare during cooking is software and needs neither). ``sim=true`` talks to
the firmware emulator, so the wizard works without hardware. Commands open the serial port for a
few seconds; they are refused while one of the user's hardware sessions is using the scale.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.auth.deps import CurrentUser, get_limiter
from app.events.clock import RealClock
from app.sensors.emulator import EmulatorPort, FirmwareEmulator
from app.sensors.serial_scale import SerialScale
from app.sensors.sim_scale import SimulatedScale
from app.sensors.source import CommandResult

router = APIRouter(prefix="/api/scale", tags=["scale"])

#: Firmware error codes in plain words.
ERRORS = {
    "NOT_STABLE": "The reading kept moving. Keep the platform still and try again.",
    "CAL_OUT_OF_RANGE": "That weight reads outside the expected range. Check the number and "
    "that the weight sits in the middle.",
    "BAD_ARGUMENT": "That weight isn't valid.",
    "NO_LOAD": "Nothing heavy enough is on the platform. Put the known weight in the middle.",
    "NO_SCALE": "No scale found. Plug in the scale's USB cable, wait a few seconds and try again.",
    "TIMEOUT": "The scale didn't answer. Unplug it, plug it back in and try again.",
}


class ScaleCommand(BaseModel):
    """One device command."""

    command: Literal["tare", "calibrate", "info"]
    grams: float | None = Field(default=None, gt=0, le=20000)
    sim: bool = False


class ScaleResult(BaseModel):
    """What the device said."""

    ok: bool
    simulated: bool
    error: str | None = None
    message: str
    data: dict[str, Any] = Field(default_factory=dict)


def _scale(sim: bool, request: Request) -> SerialScale:
    clock = RealClock()
    if sim:
        emulator: FirmwareEmulator | None = getattr(request.app.state, "scale_emulator", None)
        if emulator is None:
            emulator = FirmwareEmulator(SimulatedScale(seed=1, bowl_g=0.0, noise_g=0.2))
            request.app.state.scale_emulator = emulator  # keeps its stored calibration
        port = EmulatorPort(emulator, clock)
        return SerialScale(clock, port.device, opener=port.open, list_ports=port.ports)
    return SerialScale(clock)


async def _run(scale: SerialScale, body: ScaleCommand) -> CommandResult:
    async def pump() -> None:
        async for _ in scale.readings():
            pass

    task = asyncio.create_task(pump())
    try:
        for _ in range(60):
            if scale.connected:
                break
            await asyncio.sleep(0.1)
        if not scale.connected:
            return CommandResult(ok=False, err="NO_SCALE")
        await asyncio.sleep(1.2)  # the firmware's stability window
        result = CommandResult(ok=False, err="TIMEOUT")
        for _ in range(4):
            if body.command == "tare":
                result = await scale.tare()
            elif body.command == "calibrate":
                result = await scale.calibrate(float(body.grams or 0))
            else:
                result = await scale.get_cal()
            if result.ok or result.err != "NOT_STABLE":
                break
            await asyncio.sleep(1.0)
        return result
    finally:
        await scale.close()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@router.post("/command")
async def scale_command(body: ScaleCommand, request: Request, user: CurrentUser) -> ScaleResult:
    """Tare, calibrate with a known weight, or read the stored calibration."""
    get_limiter(request).hit("scale", user.id, 30, 60)
    if body.command == "calibrate" and body.grams is None:
        raise HTTPException(
            422, {"code": "grams_required", "message": "Enter the weight in grams."}
        )
    cooking = getattr(request.app.state, "cooking", None)
    if not body.sim and cooking is not None and cooking.has_live_hardware(user.id):
        raise HTTPException(
            409, {"code": "scale_busy", "message": "A cooking session is using the scale."}
        )
    scale = _scale(body.sim, request)
    emulator = getattr(request.app.state, "scale_emulator", None) if body.sim else None
    if emulator is not None and body.command == "calibrate":
        # Simulation: the "known weight" is placed on the simulated platform, then taken off.
        now = RealClock().monotonic()
        emulator.scale.pour(now - 10, float(body.grams or 0), rate=1e6)
    r = await _run(scale, body)
    if emulator is not None and body.command == "calibrate":
        emulator.scale.remove(RealClock().monotonic(), float(body.grams or 0), rate=1e6)
    msg = (
        {"tare": "Scale zeroed.", "calibrate": "Calibration saved.", "info": "Scale found."}[
            body.command
        ]
        if r.ok
        else ERRORS.get(r.err or "", f"The scale reported {r.err}.")
    )
    return ScaleResult(ok=r.ok, simulated=body.sim, error=r.err, message=msg, data=r.data)
