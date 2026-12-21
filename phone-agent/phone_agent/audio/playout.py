"""Model-to-caller playout queue (spec 3.2, 3.4). One frame per 20 ms tick, silence when empty.

Policies:
- fifo_yield: play in order; on a server stop/new-start of the playing stream while the caller spoke in the
  last 600 ms and more than target_ms of the old stream is queued, keep 60 ms with a fade-out and drop the rest.
- trim: bounded buffer; above max_ms drop the oldest audio down to target_ms with a 10 ms cross-fade.
Both: above hard_max_ms trim to target_ms and log it. A cut is always tied to a server event (or the size guard).
"""
from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from .audiosocket import FRAME_BYTES

log = logging.getLogger("phone_agent.playout")
SILENCE = b"\x00" * FRAME_BYTES
FRAME_MS = 20


def _fade(frames: list[bytes], out: bool = True) -> list[bytes]:
    if not frames:
        return frames
    a = np.frombuffer(b"".join(frames), dtype="<i2").astype(np.float32)
    ramp = np.linspace(1.0, 0.0, a.size) if out else np.linspace(0.0, 1.0, a.size)
    b = (a * ramp).astype("<i2").tobytes()
    return [b[i:i + FRAME_BYTES] for i in range(0, len(b), FRAME_BYTES)]


@dataclass
class Playout:
    policy: str = "fifo_yield"
    target_ms: int = 250
    max_ms: int = 450
    hard_max_ms: int = 6000
    soft_ms: int = 600
    q: deque = field(default_factory=deque)          # (stream_id, frame)
    partial: dict = field(default_factory=dict)      # stream_id -> leftover bytes
    playing: str = ""
    yield_flushes: int = 0
    dropped_ms: int = 0
    trims: int = 0
    silence_dropped_ms: int = 0
    max_depth_ms: int = 0
    events: list = field(default_factory=list)   # (reason, ms) for events.log

    def depth_ms(self) -> int:
        return len(self.q) * FRAME_MS

    def _stream_ms(self, sid: str) -> int:
        return sum(1 for s, _ in self.q if s == sid) * FRAME_MS

    def push(self, sid: str, pcm8k: bytes) -> None:
        buf = self.partial.get(sid, b"") + pcm8k
        n = len(buf) - len(buf) % FRAME_BYTES
        for i in range(0, n, FRAME_BYTES):
            self.q.append((sid, buf[i:i + FRAME_BYTES]))
        self.partial[sid] = buf[n:]
        self._guard()

    def end_stream(self, sid: str) -> None:
        rest = self.partial.pop(sid, b"")
        if rest:
            self.q.append((sid, rest + b"\x00" * (FRAME_BYTES - len(rest))))

    def server_boundary(self, sid_old: str, caller_spoke_recently: bool) -> None:
        """Called on output.audio.stop of the playing stream, or output.audio.start of a new stream."""
        if self.policy != "fifo_yield" or not sid_old:
            return
        if not caller_spoke_recently or self._stream_ms(sid_old) <= self.target_ms:
            return
        keep = 60 // FRAME_MS
        old = [f for s, f in self.q if s == sid_old]
        others = [(s, f) for s, f in self.q if s != sid_old]
        kept = _fade(old[:keep], out=True)
        dropped = len(old) - len(kept)
        self.q = deque([(sid_old, f) for f in kept] + others)
        self.partial.pop(sid_old, None)
        self.yield_flushes += 1
        self.dropped_ms += dropped * FRAME_MS
        log.info("yield flush: dropped %d ms of stream %s", dropped * FRAME_MS, sid_old)

    def _trim_to(self, ms: int, reason: str) -> None:
        drop = len(self.q) - ms // FRAME_MS
        if drop <= 0:
            return
        for _ in range(drop):
            self.q.popleft()
        if self.q:  # fade in the new head frame
            s, f = self.q[0]
            self.q[0] = (s, _fade([f], out=False)[0])
        self.trims += 1
        self.dropped_ms += drop * FRAME_MS
        self.events.append((f"trim {reason}", drop * FRAME_MS))
        log.info("trim (%s): dropped %d ms", reason, drop * FRAME_MS)

    def _drop_silence_to(self, ms: int) -> None:
        """Catch up without cutting speech: remove frames under -50 dBFS from the oldest end."""
        from .levels import dbfs
        need = len(self.q) - ms // FRAME_MS
        if need <= 0:
            return
        kept, dropped = deque(), 0
        for s, f in self.q:
            if dropped < need and dbfs(f) < -50.0:
                dropped += 1
                continue
            kept.append((s, f))
        self.q = kept
        if dropped:
            self.silence_dropped_ms += dropped * FRAME_MS
            self.events.append(("silence drop", dropped * FRAME_MS))

    def _guard(self) -> None:
        d = self.depth_ms()
        self.max_depth_ms = max(self.max_depth_ms, d)
        if d > self.hard_max_ms:
            self._trim_to(self.target_ms, "hard_max")
        elif self.policy == "trim" and d > self.soft_ms:
            self._drop_silence_to(self.target_ms)
            if self.depth_ms() > self.max_ms:
                self._trim_to(self.target_ms, "max")

    def pop(self) -> bytes:
        if not self.q:
            return SILENCE
        sid, f = self.q.popleft()
        self.playing = sid
        return f
