"""Live Interactions API client (spec 3.5): one WebSocket per call, JSON events, base64 PCM.

Uplink: 16 kHz PCM16 in 100 ms chunks, never paused (duplex rule D9).
Downlink: 24 kHz PCM16 audio events, handed to the caller's callbacks.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

import websockets

log = logging.getLogger("phone_agent.live")

PATH = "/v1beta/interactions/live"


@dataclass
class LiveConfig:
    base_url: str = "wss://generativelanguage.googleapis.com"
    auth_header: str = "x-goog-api-key"
    token: str = ""
    model: str = "gemini-live-duplex-1"
    voice: str = ""
    language: str = ""
    thinking_level: str = "low"
    open_timeout: float = 15.0


@dataclass
class Handlers:
    on_created: Optional[Callable[[str], Awaitable[None] | None]] = None
    on_audio_start: Optional[Callable[[str], Any]] = None
    on_audio: Optional[Callable[[str, bytes], Any]] = None          # stream_id, pcm16 24 kHz
    on_audio_stop: Optional[Callable[[str], Any]] = None
    on_transcript: Optional[Callable[[str, str, str], Any]] = None  # source, transcript_id, final text
    on_transcript_delta: Optional[Callable[[str, str, str], Any]] = None  # source, transcript_id, text so far
    on_function_call: Optional[Callable[[str, str, dict], Awaitable[dict]]] = None  # call_id, name, args -> result
    on_status: Optional[Callable[[dict], Any]] = None
    on_reconnect: Optional[Callable[[], Any]] = None
    on_error: Optional[Callable[[dict], Any]] = None
    on_end: Optional[Callable[[str, dict], Any]] = None             # event type, event
    on_raw: Optional[Callable[[dict], Any]] = None                  # every event except audio data (debug)


async def _maybe(fn, *a):
    if fn is None:
        return None
    r = fn(*a)
    if asyncio.iscoroutine(r):
        return await r
    return r


@dataclass
class LiveSession:
    cfg: LiveConfig
    h: Handlers = field(default_factory=Handlers)
    ws: Any = None
    interaction_id: str = ""
    key_id: str = ""              # gate key name, for x-gate-pin on reconnect
    created: asyncio.Event = field(default_factory=asyncio.Event)
    ended: asyncio.Event = field(default_factory=asyncio.Event)
    usage: dict = field(default_factory=dict)
    _texts: dict = field(default_factory=dict)
    _interim: dict = field(default_factory=dict)
    _sources: dict = field(default_factory=dict)
    _reader: Optional[asyncio.Task] = None
    _send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def open(self, pin: str = "") -> None:
        """Open the socket only (spec 3.6 step 1). Nothing is sent."""
        headers = {self.cfg.auth_header: self.cfg.token}
        if pin:
            headers["x-gate-pin"] = pin
        self.ws = await asyncio.wait_for(
            websockets.connect(self.cfg.base_url.rstrip("/") + PATH, additional_headers=headers,
                               max_size=None, ping_interval=20, ping_timeout=20,
                               # WSL mirrored networking: IPv6 connects can hang; try IPv4 and IPv6 in parallel.
                               happy_eyeballs_delay=0.25),
            self.cfg.open_timeout)
        resp = getattr(self.ws, "response", None)
        if resp is not None:
            self.key_id = resp.headers.get("x-gate-key-id", "") or self.key_id
        self._reader = asyncio.create_task(self._read())

    async def create(self, system_instruction: str, tools: list[dict]) -> None:
        gen: dict = {"thinking_level": self.cfg.thinking_level,
                     "audio_config": {"input_stream": "audio/pcm;rate=16000"}}
        speech = {k: v for k, v in (("voice", self.cfg.voice), ("language", self.cfg.language)) if v}
        if speech:
            gen["speech_config"] = speech
        await self._send({"event_type": "interaction.create", "model": self.cfg.model, "store": False,
                          "system_instruction": system_instruction, "tools": tools,
                          "generation_config": gen})

    async def connect_existing(self) -> None:
        await self._send({"event_type": "interaction.connect", "id": self.interaction_id})

    async def append_audio(self, pcm16_16k: bytes) -> None:
        if not pcm16_16k:
            return
        await self._send({"event_type": "input.audio.append", "data": base64.b64encode(pcm16_16k).decode()})

    async def function_result(self, call_id: str, name: str, result: dict, is_error: bool = False) -> None:
        await self._send({"event_type": "function_result", "call_id": call_id, "name": name,
                          "is_error": is_error, "result": result})

    # ---- side doors for mid-call hints (undocumented for Duplex; scripts/hint-test.py decides which works) ----
    async def update_tools(self, tools: list[dict]) -> None:
        await self._send({"event_type": "interaction.update", "tools": tools})

    async def send_video_frame(self, jpeg: bytes, stream_id: str = "notes") -> None:
        await self._send({"event_type": "input.video.append", "mime_type": "image/jpeg",
                          "data": base64.b64encode(jpeg).decode(), "stream_id": stream_id})

    async def complete(self, wait: float = 3.0) -> None:
        """End of every call: interaction.complete, wait for interaction.completed, close."""
        try:
            await self._send({"event_type": "interaction.complete"})
            await asyncio.wait_for(self.ended.wait(), wait)
        except Exception:
            pass
        await self.close()

    async def cancel(self) -> None:
        try:
            await self._send({"event_type": "interaction.cancel"})
        except Exception:
            pass
        await self.close()

    async def close(self) -> None:
        if self.ws is not None:
            try:
                await self.ws.close()
            except Exception:
                pass
        if self._reader and not self._reader.done():
            self._reader.cancel()

    async def _send(self, ev: dict) -> None:
        async with self._send_lock:
            await self.ws.send(json.dumps(ev))

    async def _read(self) -> None:
        try:
            async for raw in self.ws:
                if isinstance(raw, bytes):   # the server may send JSON in binary frames
                    raw = raw.decode("utf-8", "replace")
                try:
                    ev = json.loads(raw)
                except ValueError:
                    continue
                await self._dispatch(ev)
        except websockets.ConnectionClosed as e:
            log.info("live socket closed: %s", e)
            self.close_reason = f"{getattr(e, 'code', '')} {getattr(e, 'reason', '')}"
        finally:
            self.ended.set()

    async def _dispatch(self, ev: dict) -> None:
        t = ev.get("event_type", "")
        if self.h.on_raw is not None and t != "output.audio.append":
            await _maybe(self.h.on_raw, ev)
        if t == "interaction.created":
            self.interaction_id = ev.get("interaction_id") or ev.get("id") or self.interaction_id
            self.created.set()
            await _maybe(self.h.on_created, self.interaction_id)
        elif t == "output.audio.start":
            await _maybe(self.h.on_audio_start, ev.get("stream_id", ""))
        elif t == "output.audio.append":
            data = ev.get("data") or ""
            if data:
                await _maybe(self.h.on_audio, ev.get("stream_id", ""), base64.b64decode(data))
        elif t == "output.audio.stop":
            await _maybe(self.h.on_audio_stop, ev.get("stream_id", ""))
        elif t.startswith("output.transcript."):
            tid = ev.get("transcript_id", "")
            if t.endswith(".start"):
                self._sources[tid] = ev.get("source", "")
                return
            src0 = ev.get("source") or self._sources.get(tid, "")
            if ev.get("transcription_type") == "interim":
                # interim text never mixes into the final text; it only feeds the thinker early
                self._interim[tid] = self._interim.get(tid, "") + (ev.get("text") or "")
                await _maybe(self.h.on_transcript_delta, src0, tid,
                             (self._texts.get(tid, "") + self._interim[tid]).strip())
                return
            if t.endswith(".delta"):
                self._texts[tid] = self._texts.get(tid, "") + (ev.get("text") or "")
                self._interim.pop(tid, None)
                await _maybe(self.h.on_transcript_delta, src0, tid, self._texts[tid].strip())
            elif t.endswith(".stop"):
                self._interim.pop(tid, None)
                text = ev.get("text") or self._texts.pop(tid, "")
                src = ev.get("source") or self._sources.pop(tid, "")
                await _maybe(self.h.on_transcript, src, tid, text.strip())
        elif t == "function_call":
            cid, name, args = ev.get("call_id", ""), ev.get("name", ""), ev.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {"raw": args}
            asyncio.create_task(self._run_tool(cid, name, args))
        elif t == "interaction.status_update":
            self.usage.update({k: v for k, v in ev.items() if k != "event_type"})
            await _maybe(self.h.on_status, ev)
        elif t == "interaction.requires_reconnection":
            await _maybe(self.h.on_reconnect)
        elif t == "error":
            await _maybe(self.h.on_error, ev.get("error") or ev)
        elif t in ("interaction.completed", "interaction.cancelled"):
            self.usage.update({k: v for k, v in ev.items() if k != "event_type"})
            self.ended.set()
            await _maybe(self.h.on_end, t, ev)

    async def _run_tool(self, cid: str, name: str, args: dict) -> None:
        try:
            if self.h.on_function_call is None:
                raise RuntimeError("no tool handler")
            res = await asyncio.wait_for(self.h.on_function_call(cid, name, args), 12)
            await self.function_result(cid, name, res or {"ok": True})
        except Exception as e:  # tools must answer well under 15 s
            log.warning("tool %s failed: %s", name, e)
            try:
                await self.function_result(cid, name, {"error": str(e)[:200]}, is_error=True)
            except Exception:
                pass
