"""``/api/sessions``: start and end cooking sessions, logs, notes; ``/ws/cook/{id}`` live state;
``/api/setup/check``; recording upload (optional, signed URLs)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.routes.me_data import user_settings
from app.auth.deps import ACCESS_COOKIE, DB, CurrentUser, get_settings
from app.auth.tokens import read_access
from app.cooking.session import Capabilities, CookingSession, SessionRegistry
from app.db.models import ContainerTag, CookingSessionRow, RecordingMetadata, SessionNote, User
from app.db.models import Recipe as RecipeRow
from app.domain.actions import PauseTimer, ResumeTimer, ShowStep, Speak, StartTimer, TimerKind
from app.domain.events import IngredientConfirmed, TimerFired
from app.domain.recipe import Recipe
from app.engine.config import EngineConfig
from app.notes.metrics import compute_metrics
from app.notes.narrative import write_narrative
from app.storage.session_log import read_log

router = APIRouter(tags=["sessions"])


def registry(request: Request | WebSocket) -> SessionRegistry:
    """The app's live sessions."""
    reg: SessionRegistry = request.app.state.cooking
    return reg


VisionMode = Literal["real", "simulated", "manual"]


def default_vision_mode() -> VisionMode:
    """``VISION_MODE`` (real | simulated | manual), default real."""
    import os

    v = os.environ.get("VISION_MODE", "real").strip().lower()
    return v if v in ("real", "simulated", "manual") else "real"  # type: ignore[return-value]


class StartIn(BaseModel):
    """Start a session.

    ``vision``: real (your camera, streamed from this browser to the tag detector; the default),
    manual (the camera plus explicit "confirm" for ingredients), or simulated (a simulator plays
    the kitchen, always labelled SIMULATED). ``mode`` is the older name: "sim" means simulated.
    """

    recipe_id: str
    vision: VisionMode | None = None
    #: Where weights come from in real/manual mode: a USB scale if found ("auto"), or the
    #: simulated scale (labelled SIMULATED) when none is connected or asked for.
    scale_source: Literal["auto", "serial", "simulated"] = "auto"
    mode: Literal["sim", "hardware"] | None = None
    scale: bool = True
    camera: bool = True
    voice: bool = True
    #: Simulation only: "hands" (default) or "full" (also confirms steps; demos and tests).
    autopilot: Literal["off", "hands", "full"] = "hands"
    #: Simulation only: simulated seconds per real second. Real sessions refuse anything but 1.
    speed: float = Field(default=1.0, ge=0, le=100)
    #: Simulation only: skip real-time waiting while only a timer is running (demos, tests).
    #: Off by default: a 10-minute timer takes 10 minutes. Real sessions refuse it.
    fast_timers: bool = False
    #: Read the recipe out before step 1 for this session; unset = the user's setting.
    readout: Literal["on", "off", "ask"] | None = None


class SessionOut(BaseModel):
    """A session."""

    id: str
    recipe_id: str | None
    recipe_title: str
    mode: str
    status: str
    capabilities: dict[str, Any]
    started_at: datetime
    ended_at: datetime | None
    has_notes: bool = False


def _out(row: CookingSessionRow, has_notes: bool = False) -> SessionOut:
    return SessionOut(
        id=row.id,
        recipe_id=row.recipe_id,
        recipe_title=row.recipe_title,
        mode=row.mode,
        status=row.status,
        capabilities=row.capabilities,
        started_at=row.started_at,
        ended_at=row.ended_at,
        has_notes=has_notes,
    )


def _with_user_tags(recipe: Recipe, tags: list[ContainerTag]) -> Recipe:
    """Apply the user's own marker assignments to the recipe's ingredients."""
    if not tags:
        return recipe
    from app.importer.ingredients import lookup_name
    from app.recipes.pantry import matches

    ings = []
    for ing in recipe.ingredients:
        tag = next(
            (t for t in tags if matches(lookup_name(t.ingredient), lookup_name(ing.name))), None
        )
        ings.append(ing.model_copy(update={"container_tag_id": tag.marker_id}) if tag else ing)
    return recipe.model_copy(update={"ingredients": ings})


def resolve_vision(body: StartIn) -> VisionMode:
    """Explicit ``vision``, else the legacy ``mode``, else ``VISION_MODE`` (default real)."""
    if body.vision is not None:
        return body.vision
    if body.mode == "sim":
        return "simulated"
    if body.mode == "hardware":
        return "real"
    return default_vision_mode()


def _registry(recipe: Recipe, tags: list[ContainerTag]) -> Any:
    """Marker -> ingredient: data/containers.json, overridden by the user's own tags, plus any
    tagged recipe ingredient."""
    from app.vision.markers import Container, ContainerRegistry

    base = ContainerRegistry.from_file()
    for t in tags:
        base.containers[t.marker_id] = Container(t.marker_id, t.ingredient, t.label or t.ingredient)
    return ContainerRegistry.from_recipe(recipe, base=base)


def _scale(request: Request, source: str) -> tuple[Any, Any]:
    """(ScaleSource, the SimulatedScale when simulated else None)."""
    from app.sensors.serial_scale import SerialScale, candidate_ports, list_serial_ports
    from app.sensors.sim_scale import SimulatedScale
    from app.sensors.source import SimulatedScaleSource

    clock = request.app.state.clock
    port = os.environ.get("SOUS_CHEF_SCALE_PORT") or None
    if source == "serial" or (source == "auto" and (port or candidate_ports(list_serial_ports()))):
        return SerialScale(clock, port), None
    sim = SimulatedScale(seed=7, bowl_g=0.0, noise_g=0.3)
    return SimulatedScaleSource(sim, clock), sim


def _live(
    request: Request,
    recipe: Recipe,
    vision: VisionMode,
    scale_source: str,
    config: EngineConfig,
    registry: Any,
    log: Any,
    meta: dict[str, Any],
) -> Any:
    """A real-time session: this browser's camera through the tag detector, and the scale."""
    from app.dashboard.live import LiveSession
    from app.vision.camera import BrowserStreamSource, WebcamSource

    clock = request.app.state.clock
    cam_env = os.environ.get("SOUS_CHEF_CAMERA", "browser")
    if cam_env == "none":
        camera: Any = None
    elif cam_env == "browser":
        camera = BrowserStreamSource(clock, name="browser")
    else:
        camera = WebcamSource(clock, int(cam_env) if cam_env.isdigit() else cam_env)
    scale, sim_scale = _scale(request, scale_source)
    live = LiveSession(
        recipe, clock, scale, camera, config=config, registry=registry, log=log, log_meta=meta
    )
    live.sim_scale = sim_scale
    return live


class DebugTimer(BaseModel):
    """One timer, as the engine sees it."""

    id: str
    label: str
    kind: str
    step_id: str | None
    duration_s: int
    running_s: float
    remaining_s: float
    state: str


class DebugSessionTimers(BaseModel):
    """A session's timers (``/debug/timers``)."""

    session_id: str
    recipe: str
    step_id: str
    status: str
    now: float
    clock: str
    time_scale: dict[str, Any]
    ended: bool
    timers: list[DebugTimer]


@router.get("/api/debug/timers")
def debug_timers(request: Request, user: CurrentUser) -> list[DebugSessionTimers]:
    """Your live sessions' timers: id, step, duration, running time, remaining and state."""
    return [
        DebugSessionTimers.model_validate(cs.timers_debug())
        for cs in registry(request).of_user(user.id)
    ]


@router.post("/api/sessions", status_code=201)
async def start_session(body: StartIn, request: Request, user: CurrentUser, db: DB) -> SessionOut:
    """Start a cooking session for a recipe (simulated sensors or real hardware)."""
    rrow = db.get(RecipeRow, body.recipe_id)
    if rrow is None or rrow.status != "visible":
        raise HTTPException(404, "Recipe not found.")
    if resolve_vision(body) != "simulated" and (body.speed != 1 or body.fast_timers):
        raise HTTPException(
            400, "Real sessions run on the real clock: speed must be 1 and fast timers off."
        )
    recipe = Recipe.model_validate(rrow.body)
    tags = list(db.scalars(select(ContainerTag).where(ContainerTag.user_id == user.id)))
    recipe = _with_user_tags(recipe, tags)
    caps = Capabilities(scale=body.scale, camera=body.camera, voice=body.voice)
    row = CookingSessionRow(
        user_id=user.id,
        recipe_id=rrow.id,
        recipe_title=rrow.title,
        mode="sim" if resolve_vision(body) == "simulated" else resolve_vision(body),
        capabilities=caps.__dict__,
    )
    db.add(row)
    db.flush()
    log_path = get_settings(request).session_log_dir / user.id / f"{row.id}.jsonl"
    row.log_path = str(log_path)
    vision = resolve_vision(body)
    prefs = user_settings(user.settings)
    config = EngineConfig(
        verbosity=prefs.verbosity,
        vision_mode=vision,
        readout=body.readout or prefs.readout,
        speech_rate=prefs.voice_speed,
    )
    reg = _registry(recipe, tags)
    meta = {"session": row.id, "vision_mode": vision}

    def live_factory(log: Any) -> Any:
        return _live(request, recipe, vision, body.scale_source, config, reg, log, meta)

    cs = CookingSession(
        row.id,
        recipe,
        mode="sim" if vision == "simulated" else "hardware",
        capabilities=caps,
        log_path=log_path,
        autopilot=body.autopilot,
        speed=body.speed,
        hardware_factory=None if vision == "simulated" else live_factory,
        fast_timers=body.fast_timers,
        config=config,
    )
    # The voice that joins this session speaks with the user's voice and speed.
    cs.voice_overrides = {
        "voice": prefs.voice,
        "rate": prefs.voice_speed,
        "verbosity": prefs.verbosity,
    }
    registry(request).add(cs, user.id)
    db.commit()
    await cs.start()
    return _out(row)


def _own(db: DB, sid: str, user: User) -> CookingSessionRow:
    row = db.get(CookingSessionRow, sid)
    if row is None or row.user_id != user.id:
        raise HTTPException(404, "Not found.")
    return row


class CommandIn(BaseModel):
    """A button or typed command."""

    text: str = Field(min_length=1, max_length=200)


@router.post("/api/sessions/{sid}/command", status_code=204)
def command(sid: str, body: CommandIn, request: Request, user: CurrentUser) -> Response:
    """Next / repeat / pause / resume / done... (the voice fallback buttons)."""
    cs = registry(request).get(sid, user.id)
    if cs is None or cs.ended:
        raise HTTPException(404, "No live session.")
    cs.command(body.text)
    return Response(status_code=204)


@router.post("/api/sessions/{sid}/confirm-ingredient", status_code=204)
def confirm_ingredient(sid: str, request: Request, user: CurrentUser) -> Response:
    """The "Confirm sugar manually" button: an explicit user confirmation, logged as manual.
    The engine only accepts it where manual confirmation is allowed (manual mode, an
    ingredient without a tag, or a camera that has been lost for a while) and says so if not."""
    cs = registry(request).get(sid, user.id)
    if cs is None:
        raise HTTPException(404, "Not found.")
    snap = cs.snapshot()
    expected = snap.get("expected") or {}
    if snap.get("detection", {}).get("state") not in ("looking", "candidate", "wrong"):
        raise HTTPException(409, "Nothing is waiting for an ingredient right now.")
    cs.post_event(
        IngredientConfirmed(
            source="user",
            marker_id=None,
            ingredient=str(expected.get("ingredient", "")),
            evidence="manual",
        )
    )
    cs.on_heard(f"confirm {expected.get('ingredient', '')}", button=True)
    return Response(status_code=204)


@router.post("/api/sessions/{sid}/end")
async def end_session(sid: str, request: Request, user: CurrentUser, db: DB) -> SessionOut:
    """End a session (or acknowledge that it finished)."""
    row = _own(db, sid, user)
    cs = registry(request).get(sid, user.id)
    if cs is not None:
        await cs.stop("user")
        completed = cs.end_reason in ("completed", "finished")
        registry(request).sessions.pop(sid, None)
    else:
        completed = row.status == "completed"
    if row.status == "running":
        row.status = "completed" if completed else "abandoned"
        row.ended_at = datetime.now(UTC)
    return _out(row)


@router.get("/api/sessions")
def list_sessions(user: CurrentUser, db: DB) -> list[SessionOut]:
    """The user's sessions, newest first."""
    rows = db.scalars(
        select(CookingSessionRow)
        .where(CookingSessionRow.user_id == user.id)
        .order_by(CookingSessionRow.started_at.desc())
    )
    noted = set(db.scalars(select(SessionNote.session_id).where(SessionNote.user_id == user.id)))
    return [_out(r, r.id in noted) for r in rows]


@router.get("/api/sessions/{sid}")
def get_session(sid: str, user: CurrentUser, db: DB) -> SessionOut:
    """One session."""
    return _out(_own(db, sid, user))


@router.get("/api/sessions/{sid}/log")
def get_log(sid: str, user: CurrentUser, db: DB) -> FileResponse:
    """The engine's JSONL session log (replayable with ``app.storage.replay``)."""
    row = _own(db, sid, user)
    if not row.log_path or not Path(row.log_path).exists():
        raise HTTPException(404, "No log.")
    return FileResponse(
        row.log_path, media_type="application/x-ndjson", filename=f"session-{sid}.jsonl"
    )


@router.get("/api/sessions/{sid}/timeline")
def timeline(sid: str, user: CurrentUser, db: DB) -> dict[str, Any]:
    """Event markers for the review player (seconds from the session start)."""
    row = _own(db, sid, user)
    if not row.log_path or not Path(row.log_path).exists():
        raise HTTPException(404, "No log.")
    log = read_log(Path(row.log_path))
    if not log.events:
        return {"markers": []}
    t0 = log.events[0].ts_mono
    marks: list[dict[str, Any]] = []
    for ev, acts in zip(log.events, log.actions, strict=True):
        t = round(ev.ts_mono - t0, 2)
        for a in acts:
            if isinstance(a, ShowStep):
                marks.append(
                    {"t": t, "kind": "step", "label": f"Step {a.order}: {a.instruction_text}"}
                )
            elif isinstance(a, Speak) and a.key in ("wrong", "overshoot"):
                kind = "wrong_container" if a.key == "wrong" else "overshoot"
                marks.append({"t": t, "kind": kind, "label": a.text})
            elif isinstance(a, StartTimer) and a.kind is not TimerKind.INTERNAL:
                marks.append({"t": t, "kind": "timer", "label": f"{a.label} timer started"})
            elif isinstance(a, PauseTimer):
                marks.append({"t": t, "kind": "timer", "label": "Timer paused"})
            elif isinstance(a, ResumeTimer):
                marks.append({"t": t, "kind": "timer", "label": f"{a.label} timer resumed"})
        if isinstance(ev, TimerFired) and not ev.timer_id.startswith(("mix", "internal")):
            marks.append({"t": t, "kind": "timer", "label": f"{ev.label} done"})
    return {"recipe": log.recipe.title, "markers": marks}


class NotesOut(BaseModel):
    """Performance notes: the metrics and the narrative written from them."""

    status: str
    metrics: dict[str, Any]
    narrative: dict[str, Any]


async def _generate(app: Any, note_id: str, log_path: str) -> None:
    factory = app.state.db_factory
    try:
        m = compute_metrics(read_log(Path(log_path)))
        n = await write_narrative(m, getattr(app.state, "llm_client", None))
        with factory() as db:
            note = db.get(SessionNote, note_id)
            if note is not None:
                note.metrics, note.narrative, note.status = m, n.model_dump(), "ready"
                db.commit()
    except Exception:
        with factory() as db:
            note = db.get(SessionNote, note_id)
            if note is not None:
                note.status = "failed"
                db.commit()


@router.post("/api/sessions/{sid}/notes", status_code=202)
async def request_notes(sid: str, request: Request, user: CurrentUser, db: DB) -> NotesOut:
    """Generate notes in the background (metrics are computed in code; see notes/)."""
    row = _own(db, sid, user)
    if not row.log_path or not Path(row.log_path).exists():
        raise HTTPException(409, "The session has no log yet.")
    note = db.scalar(select(SessionNote).where(SessionNote.session_id == sid))
    if note is None:
        note = SessionNote(session_id=sid, user_id=user.id)
        db.add(note)
    note.status = "pending"
    db.commit()
    task = asyncio.get_running_loop().create_task(_generate(request.app, note.id, row.log_path))
    request.app.state.bg_tasks.add(task)
    task.add_done_callback(request.app.state.bg_tasks.discard)
    return NotesOut(status="pending", metrics={}, narrative={})


@router.get("/api/sessions/{sid}/notes")
def get_notes(sid: str, user: CurrentUser, db: DB) -> NotesOut:
    """The notes (status pending, ready or failed)."""
    _own(db, sid, user)
    note = db.scalar(select(SessionNote).where(SessionNote.session_id == sid))
    if note is None:
        raise HTTPException(404, "No notes yet.")
    return NotesOut(status=note.status, metrics=note.metrics, narrative=note.narrative)


@router.websocket("/ws/cook/{sid}")
async def cook_ws(ws: WebSocket, sid: str) -> None:
    """Live state of a session for its owner (snapshots about 5 times a second)."""
    await ws.accept()
    uid = read_access(ws.cookies.get(ACCESS_COOKIE) or "", ws.app.state.settings.jwt_secret)
    cs = registry(ws).get(sid, uid) if uid else None
    if cs is None:
        await ws.send_text(json.dumps({"type": "error", "code": "not_found"}))
        await ws.close(code=4004)
        return

    async def send(msg: dict[str, Any]) -> None:
        await ws.send_text(json.dumps(msg, separators=(",", ":"), default=str))

    unsub = cs.subscribe(send)
    try:
        await send(cs.snapshot())
        while True:
            msg = json.loads(await ws.receive_text())
            if msg.get("type") == "command" and msg.get("text"):
                cs.command(str(msg["text"])[:200])
            elif msg.get("type") == "sync":
                await send(cs.snapshot())  # back from a hidden tab: the timers as they are now
    except (WebSocketDisconnect, RuntimeError, ValueError):
        pass
    finally:
        unsub()


@router.get("/api/setup/check")
def setup_check(
    user: CurrentUser, db: DB, recipe_id: str, mode: Literal["sim", "hardware"] = "sim"
) -> dict[str, Any]:
    """Server-side readiness: scale, tag mapping vs the recipe. (Camera and mic are checked in
    the browser.) Each failure carries a plain fix instruction."""
    rrow = db.get(RecipeRow, recipe_id)
    if rrow is None:
        raise HTTPException(404, "Recipe not found.")
    recipe = Recipe.model_validate(rrow.body)
    tags = list(db.scalars(select(ContainerTag).where(ContainerTag.user_id == user.id)))
    recipe = _with_user_tags(recipe, tags)
    if mode == "sim":
        scale = {"ok": True, "simulated": True, "detail": "Simulated scale (no hardware)."}
    else:
        from app.sensors.serial_scale import candidate_ports, list_serial_ports

        ports = candidate_ports(list_serial_ports())
        scale = {
            "ok": True,
            "simulated": not ports,
            "ports": ports,
            "detail": "Scale found."
            if ports
            else "No USB scale found, so a SIMULATED scale is used (labelled on screen; it "
            "only starts weighing after the camera confirms the container). Plug in the "
            "scale and check again to weigh for real.",
        }
    needed = [
        {
            "ingredient": i.name,
            "marker_id": i.container_tag_id,
            "mapped": i.container_tag_id is not None,
        }
        for i in recipe.ingredients
        if i.container_tag_id is not None
    ]
    return {
        "scale": scale,
        "tags": needed,
        "tags_ok": all(t["mapped"] for t in needed),
        "tags_detail": "Print and stick the markers listed here (Settings → Container tags).",
    }


# --- optional cloud copy of recordings (signed URLs) -----------------------------------------
def _sign(secret: str, payload: dict[str, Any]) -> str:
    raw = base64.urlsafe_b64encode(json.dumps(payload, sort_keys=True).encode()).decode()
    sig = hmac.new(secret.encode(), raw.encode(), hashlib.sha256).hexdigest()
    return f"{raw}.{sig}"


def _verify(secret: str, token: str) -> dict[str, Any]:
    try:
        raw, sig = token.rsplit(".", 1)
    except ValueError as e:
        raise HTTPException(403, "Bad link.") from e
    good = hmac.new(secret.encode(), raw.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(good, sig):
        raise HTTPException(403, "Bad link.")
    payload: dict[str, Any] = json.loads(base64.urlsafe_b64decode(raw))
    if payload["exp"] < time.time():
        raise HTTPException(403, "This link has expired.")
    return payload


@router.post("/api/me/recordings/{rid}/upload-url")
def upload_url(rid: str, request: Request, user: CurrentUser, db: DB) -> dict[str, Any]:
    """A short-lived signed URL to upload one recording, only if the user opted in to cloud
    storage (Settings → Recording). Videos are otherwise never sent to the server."""
    rec = db.get(RecordingMetadata, rid)
    if rec is None or rec.user_id != user.id:
        raise HTTPException(404, "Not found.")
    if (user.settings or {}).get("recording_storage") != "cloud":
        raise HTTPException(409, "Cloud upload is off. Turn it on in Settings → Recording first.")
    exp = int(time.time()) + 600
    tok = _sign(get_settings(request).jwt_secret, {"u": user.id, "r": rid, "op": "put", "exp": exp})
    return {"url": f"/api/uploads/{tok}", "method": "PUT", "expires": exp}


@router.put("/api/uploads/{token}", status_code=204)
async def put_upload(token: str, request: Request, db: DB) -> Response:
    """Store an uploaded recording (signed URL; 500 MB max)."""
    p = _verify(get_settings(request).jwt_secret, token)
    if p.get("op") != "put":
        raise HTTPException(403, "Bad link.")
    rec = db.get(RecordingMetadata, p["r"])
    if rec is None or rec.user_id != p["u"]:
        raise HTTPException(404, "Not found.")
    dest = get_settings(request).upload_dir / p["u"] / f"{p['r']}.bin"
    dest.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    with dest.open("wb") as f:
        async for chunk in request.stream():
            size += len(chunk)
            if size > 500 * 1024 * 1024:
                raise HTTPException(413, "Too large.")
            f.write(chunk)
    rec.storage, rec.object_key, rec.size_bytes = "cloud", str(dest.name), size
    return Response(status_code=204)


@router.get("/api/me/recordings/{rid}/download-url")
def download_url(rid: str, request: Request, user: CurrentUser, db: DB) -> dict[str, Any]:
    """A short-lived signed URL to download an uploaded recording."""
    rec = db.get(RecordingMetadata, rid)
    if rec is None or rec.user_id != user.id or rec.storage != "cloud":
        raise HTTPException(404, "Not found.")
    exp = int(time.time()) + 600
    tok = _sign(get_settings(request).jwt_secret, {"u": user.id, "r": rid, "op": "get", "exp": exp})
    return {"url": f"/api/uploads/{tok}", "expires": exp}


@router.get("/api/uploads/{token}")
def get_upload(token: str, request: Request) -> FileResponse:
    """Download through a signed URL."""
    p = _verify(get_settings(request).jwt_secret, token)
    if p.get("op") != "get":
        raise HTTPException(403, "Bad link.")
    path = get_settings(request).upload_dir / p["u"] / f"{p['r']}.bin"
    if not path.exists():
        raise HTTPException(404, "Not found.")
    return FileResponse(path, media_type="application/octet-stream")
