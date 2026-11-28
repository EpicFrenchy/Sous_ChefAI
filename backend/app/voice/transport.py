"""Transport-level voice session handling, independent of FastAPI.

``VoiceSessionRegistry`` keeps sessions alive across reconnects for ``RESUME_TTL_S``.
``VoiceConnectionHandler`` speaks the protocol on one connection: hello/resume, keepalive,
mic frame validation (dedupe, gap fill), and dispatch to a pluggable ``AudioConsumer``.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np

from app.events.clock import Clock
from app.voice.audio import F32, dbfs, pcm16_to_float, peak_dbfs
from app.voice.protocol import (
    DEAD_AFTER_S,
    FRAME_SAMPLES,
    KEEPALIVE_S,
    MIC_SAMPLE_RATE,
    PROTOCOL_VERSION,
    RESUME_TTL_S,
    ClientMessage,
    FrameFlags,
    FrameKind,
    Hello,
    Ping,
    Pong,
    ProtocolError,
    decode_frame,
    encode_frame,
    parse_client_message,
    seq_gap,
    server_message,
)

SendJson = Callable[[dict[str, Any]], Awaitable[None]]
SendBytes = Callable[[bytes], Awaitable[None]]


class Outbox:
    """How a session talks back to whichever connection is currently attached.

    While detached, JSON messages are dropped except ``keep`` ones (e.g. SAFETY speech), which are
    replayed on resume; audio is dropped (it would be stale).
    """

    def __init__(self) -> None:
        self._json: SendJson | None = None
        self._bytes: SendBytes | None = None
        self.pending: list[dict[str, Any]] = []
        self.tts_seq = 0

    def attach(self, send_json: SendJson, send_bytes: SendBytes) -> None:
        """Attach a live connection."""
        self._json, self._bytes = send_json, send_bytes

    def detach(self) -> None:
        """Connection lost."""
        self._json = self._bytes = None

    @property
    def attached(self) -> bool:
        """Whether a connection is attached."""
        return self._json is not None

    async def json(self, msg: dict[str, Any], keep: bool = False) -> None:
        """Send a JSON message (or queue it if ``keep`` and detached)."""
        if self._json is None:
            if keep:
                self.pending.append(msg)
            return
        try:
            await self._json(msg)
        except Exception:
            self.detach()
            if keep:
                self.pending.append(msg)

    async def audio(self, utt_id: int, pcm: bytes, last: bool) -> None:
        """Send one TTS chunk."""
        if self._bytes is None:
            return
        flags = FrameFlags.LAST if last else FrameFlags.NONE
        frame = encode_frame(FrameKind.TTS_PCM, self.tts_seq, utt_id, pcm, flags)
        self.tts_seq += 1
        try:
            await self._bytes(frame)
        except Exception:
            self.detach()

    async def flush_pending(self) -> None:
        """Replay queued messages after a resume."""
        msgs, self.pending = self.pending, []
        for m in msgs:
            await self.json(m, keep=True)


class AudioConsumer(Protocol):
    """Receives validated mic audio and control messages for one session."""

    async def on_audio(self, samples: F32, t: float, muted: bool) -> None:
        """20 ms of 16 kHz float audio at server clock time ``t``."""

    async def on_message(self, msg: ClientMessage) -> None:
        """A non-transport client message (playback, ptt, settings, text, selftest)."""

    async def on_attach(self, resumed: bool) -> None:
        """A connection attached (new or resumed)."""

    async def close(self) -> None:
        """Session expired or ended."""


class LevelOnlyConsumer:
    """Minimal consumer: reports mic level. Used before the full pipeline is wired in."""

    def __init__(self, outbox: Outbox, clock: Clock) -> None:
        self.outbox = outbox
        self.clock = clock
        self._acc: list[F32] = []
        self._last_sent = 0.0

    async def on_audio(self, samples: F32, t: float, muted: bool) -> None:
        """Report level at about 5 Hz."""
        self._acc.append(samples)
        if t - self._last_sent >= 0.2:
            x = np.concatenate(self._acc)
            self._acc.clear()
            self._last_sent = t
            await self.outbox.json(
                server_message("level", dbfs=round(dbfs(x), 1), peak_dbfs=round(peak_dbfs(x), 1))
            )

    async def on_message(self, msg: ClientMessage) -> None:
        """Ignore."""

    async def on_attach(self, resumed: bool) -> None:
        """Nothing to do."""

    async def close(self) -> None:
        """Nothing to release."""


@dataclass
class VoiceSession:
    """A session that may outlive individual connections."""

    id: str
    outbox: Outbox
    consumer: AudioConsumer
    last_mic_seq: int | None = None
    frames: int = 0
    gaps: int = 0
    duplicates: int = 0
    detached_at: float | None = None
    stats: dict[str, Any] = field(default_factory=dict)


#: (outbox, session id, connection options such as {"recipe": ...}) -> consumer
ConsumerFactory = Callable[[Outbox, str, dict[str, str]], AudioConsumer]


class VoiceSessionRegistry:
    """Sessions by id, with resume TTL."""

    def __init__(self, clock: Clock, factory: ConsumerFactory, ttl_s: float = RESUME_TTL_S) -> None:
        self.clock = clock
        self.factory = factory
        self.ttl_s = ttl_s
        self.sessions: dict[str, VoiceSession] = {}

    def create(self, options: dict[str, str] | None = None) -> VoiceSession:
        """New session."""
        sid = secrets.token_urlsafe(12)
        outbox = Outbox()
        s = VoiceSession(sid, outbox, self.factory(outbox, sid, dict(options or {})))
        self.sessions[sid] = s
        return s

    def resume(self, sid: str | None) -> VoiceSession | None:
        """Session to resume, if still within the TTL."""
        if sid is None:
            return None
        s = self.sessions.get(sid)
        if s is None:
            return None
        if s.detached_at is not None and self.clock.monotonic() - s.detached_at > self.ttl_s:
            return None
        return s

    async def expire(self) -> list[str]:
        """Close sessions detached for longer than the TTL. Returns expired ids."""
        now = self.clock.monotonic()
        dead = [
            sid
            for sid, s in self.sessions.items()
            if s.detached_at is not None and now - s.detached_at > self.ttl_s
        ]
        for sid in dead:
            await self.sessions.pop(sid).consumer.close()
        return dead


class VoiceConnectionHandler:
    """Protocol state for one WebSocket connection."""

    def __init__(
        self,
        registry: VoiceSessionRegistry,
        send_json: SendJson,
        send_bytes: SendBytes,
        options: dict[str, str] | None = None,
    ) -> None:
        self.registry = registry
        self.options = dict(options or {})
        self.send_json = send_json
        self.send_bytes = send_bytes
        self.session: VoiceSession | None = None
        self.last_rx = registry.clock.monotonic()

    async def on_text(self, text: str) -> bool:
        """Handle a text frame. Returns False if the connection must close."""
        self.last_rx = self.registry.clock.monotonic()
        try:
            msg = parse_client_message(text)
        except ProtocolError as e:
            await self.send_json(
                server_message("error", code="bad_message", message=str(e), fatal=False)
            )
            return True
        if isinstance(msg, Hello):
            return await self._hello(msg)
        if self.session is None:
            await self.send_json(
                server_message("error", code="no_hello", message="send hello first", fatal=True)
            )
            return False
        if isinstance(msg, Ping):
            await self.send_json(server_message("pong", t=msg.t))
        elif isinstance(msg, Pong):
            self.session.stats["rtt_ms"] = round(self.registry.clock.wall() * 1000 - msg.t, 1)
        else:
            await self.session.consumer.on_message(msg)
        return True

    async def _hello(self, msg: Hello) -> bool:
        if (
            msg.protocol != PROTOCOL_VERSION
            or msg.sample_rate != MIC_SAMPLE_RATE
            or msg.frame_samples != FRAME_SAMPLES
        ):
            await self.send_json(
                server_message(
                    "error",
                    code="bad_audio_format",
                    message=(
                        f"need protocol {PROTOCOL_VERSION}, {MIC_SAMPLE_RATE} Hz, "
                        f"{FRAME_SAMPLES}-sample frames"
                    ),
                    fatal=True,
                )
            )
            return False
        s = self.registry.resume(msg.session_id)
        resumed = s is not None
        if s is None:
            s = self.registry.create(self.options)
        s.detached_at = None
        self.session = s
        s.outbox.attach(self.send_json, self.send_bytes)
        await self.send_json(
            server_message(
                "welcome",
                protocol=PROTOCOL_VERSION,
                session_id=s.id,
                resumed=resumed,
                sample_rate=MIC_SAMPLE_RATE,
                frame_samples=FRAME_SAMPLES,
                keepalive_s=KEEPALIVE_S,
                resume_ttl_s=self.registry.ttl_s,
            )
        )
        await s.consumer.on_attach(resumed)
        if resumed:
            await s.outbox.flush_pending()
        return True

    async def on_bytes(self, data: bytes) -> bool:
        """Handle a binary frame. Returns False if the connection must close."""
        self.last_rx = self.registry.clock.monotonic()
        s = self.session
        if s is None:
            await self.send_json(
                server_message("error", code="no_hello", message="send hello first", fatal=True)
            )
            return False
        try:
            f = decode_frame(data)
        except ProtocolError as e:
            fatal = "mic frame must be" in str(e)
            await self.send_json(
                server_message(
                    "error",
                    code="bad_audio_format" if fatal else "bad_message",
                    message=str(e),
                    fatal=fatal,
                )
            )
            return not fatal
        if f.kind is not FrameKind.MIC_PCM:
            await self.send_json(
                server_message(
                    "error", code="bad_message", message="clients send MIC_PCM only", fatal=False
                )
            )
            return True
        gap = seq_gap(s.last_mic_seq, f.seq)
        if gap < 0:
            s.duplicates += 1
            return True
        t = self.registry.clock.monotonic()
        if gap:
            s.gaps += gap
            silence = np.zeros(FRAME_SAMPLES, dtype=np.float32)
            for _ in range(min(gap, 50)):  # cap fill at 1 s
                await s.consumer.on_audio(silence, t, True)
        s.last_mic_seq = f.seq
        s.frames += 1
        await s.consumer.on_audio(pcm16_to_float(f.payload), t, bool(f.flags & FrameFlags.MUTED))
        return True

    def dead(self) -> bool:
        """No traffic for DEAD_AFTER_S."""
        return self.registry.clock.monotonic() - self.last_rx > DEAD_AFTER_S

    def detach(self) -> None:
        """Connection closed: keep the session for resume."""
        if self.session is not None:
            self.session.outbox.detach()
            self.session.detached_at = self.registry.clock.monotonic()


async def keepalive_loop(
    handler: VoiceConnectionHandler, close: Callable[[], Awaitable[None]]
) -> None:
    """Ping every KEEPALIVE_S; close if the peer goes silent."""
    clock = handler.registry.clock
    while True:
        await asyncio.sleep(KEEPALIVE_S)
        if handler.dead():
            await close()
            return
        await handler.send_json(server_message("ping", t=round(clock.wall() * 1000, 1)))


def dumps(msg: dict[str, Any]) -> str:
    """Compact JSON."""
    return json.dumps(msg, separators=(",", ":"))
