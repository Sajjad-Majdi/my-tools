"""A voice session that starts while the phone still rings (Sajjad, 2026-12-22: the model greets live, with no silence).

The model needs about 2 s from socket to first word. So the session is created at the first ring and gets silence; what it
says is kept here and handed to the call when it is answered. Nothing it does before that is lost or heard.
"""
from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable

from ..audio.levels import dbfs
from .client import Handlers, LiveSession

SILENCE_16K = b"\0" * 3200


class Warm:
    def __init__(self, open_live: Callable[[], Awaitable[LiveSession]], prompt: str, tools: list, started=None):
        self.live: LiveSession | None = None
        self.setup = (prompt, tools)
        self._events: list = []
        self._open, self._started = open_live, started
        self._feed: asyncio.Task | None = None
        self.voice = asyncio.Event()       # its first word is here
        self.t0 = time.monotonic()
        self.times: dict = {}              # step -> ms since the ring
        self.ready = asyncio.ensure_future(self._start())

    async def _start(self) -> None:
        live = await self._open()
        if live.ended.is_set():
            raise RuntimeError("socket closed")
        self._mark("open")
        keep = lambda name: lambda *a: self._keep(name, a)
        live.h = Handlers(**{n: keep(n) for n in ("on_created", "on_audio_start", "on_audio", "on_audio_stop",
                                                  "on_transcript", "on_transcript_delta", "on_reconnect", "on_error", "on_end")})
        self.live = live
        await live.create(*self.setup)
        if self._started:
            self._started(live.key_id)
        self._feed = asyncio.ensure_future(self._silence())

    def _mark(self, step: str) -> None:
        self.times.setdefault(step, int((time.monotonic() - self.t0) * 1000))

    def _keep(self, name: str, a: tuple) -> None:
        self._events.append((name, a))
        if name == "on_audio":
            self._mark("audio")
            if not self.voice.is_set() and dbfs(a[1]) > -50.0:
                self._mark("voice")
                self.voice.set()

    async def _silence(self) -> None:
        loop = asyncio.get_running_loop()
        t = loop.time()
        while not self.live.ended.is_set():
            await self.live.append_audio(SILENCE_16K)
            t += 0.1
            await asyncio.sleep(max(0.0, t - loop.time()))

    def hand_over(self, h: Handlers) -> LiveSession:
        """No await in here: no event can slip in between the replay and the new handlers."""
        if self._feed:
            self._feed.cancel()
        spoke = False
        for name, a in self._events:
            if name == "on_audio" and not spoke:      # the silence before the first word is waiting time: drop it
                spoke = dbfs(a[1]) > -50.0
                if not spoke:
                    continue
            r = getattr(h, name)(*a) if getattr(h, name) else None
            if asyncio.iscoroutine(r):
                asyncio.ensure_future(r)
        self.live.h = h
        return self.live

    async def close(self) -> None:
        self.ready.cancel()
        if self._feed:
            self._feed.cancel()
        if self.live is not None:
            await self.live.close()
