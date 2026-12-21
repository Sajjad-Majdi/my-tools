"""One call: AudioSocket <-> Gemini Live Duplex, driven by a 20 ms master clock (spec 3.2-3.8).

Duplex rule (D9): caller audio always flows to the model and model audio always flows to the caller.
Nothing here pauses, mutes or replaces caller audio, and input.audio.stop is never sent.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Awaitable, Callable, Optional

from ..agent import tools as agent_tools
from ..agent.spec import Agent, build_prompt
from ..audio.audiosocket import FRAME_BYTES, AudioSocketConn
from ..audio.levels import SpeechMeter, dbfs
from ..audio.playout import SILENCE, Playout
from ..audio.recorder import Recorder
from ..audio.resample import StreamResampler
from ..live.client import Handlers, LiveSession
from .store import CallStore

log = logging.getLogger("phone_agent.call")
TICK = 0.020
FAREWELL = re.compile(r"خداحافظ|خدانگهدار|روز خوش|goodbye|bye", re.I)


@dataclass
class CallOptions:
    playout_policy: str = "fifo_yield"
    target_ms: int = 250
    max_ms: int = 450
    hard_max_ms: int = 6000
    uplink_chunk_ms: int = 100
    yield_window_s: float = 0.6
    farewell_silence_s: float = 2.5
    reconnect_wait_s: float = 5.0
    max_minutes: Optional[int] = None
    soft_ms: int = 600
    uplink_q_max: int = 30


@dataclass
class CallSession:
    conn: AudioSocketConn
    live: LiveSession
    agent: Agent
    store: CallStore
    direction: str                     # "inbound" | "outbound"
    other: str = ""
    task: str = ""
    opts: CallOptions = field(default_factory=CallOptions)
    send_dtmf: Optional[Callable[[str], Awaitable[None]]] = None
    reopen: Optional[Callable[[str], Awaitable[LiveSession]]] = None   # pin -> new socket (reconnect)
    thinker: Optional[object] = None        # agent.thinker.Thinker; never in the audio path
    plan: str = ""                          # outbound call plan from the thinker model

    def __post_init__(self):
        self.playout = Playout(self.opts.playout_policy, self.opts.target_ms, self.opts.max_ms, self.opts.hard_max_ms,
                               self.opts.soft_ms)
        self.up_rs = StreamResampler(8000, 16000, low_delay=True)
        self.down_rs = StreamResampler(24000, 8000, low_delay=True)
        self.caller_meter = SpeechMeter()
        self.agent_meter = SpeechMeter(threshold_db=-50.0, min_ms=20)
        self.rec = Recorder(self.store.dir / "audio.wav")
        self.end_cause = ""
        self.ending = asyncio.Event()
        self.created = False
        self.chunk = b""
        self.up_buf = b""
        self.uplink_q: asyncio.Queue[bytes] = asyncio.Queue()
        self.latency_ms: list[int] = []
        self._await_reply_since: Optional[float] = None
        self._farewell_t: Optional[float] = None
        self._caller_bye = False
        self._end_call_requested = False
        self._tr_start: dict[str, int] = {}
        self.t_answer = datetime.now()
        self.chunks_sent = 0
        self.stats = {"uplink_silence_fills": 0, "uplink_frame_drops": 0, "uplink_q_drops": 0,
                      "uplink_send_failures": 0, "worst_tick_late_ms": 0}
        self._last_push_t = 0.0
        self.messages: list[dict] = []
        self.task_status, self.task_result = "open", ""
        self._hint_last, self._hint_t, self._hint_n = "", 0.0, 0
        self._hint_task: Optional[asyncio.Task] = None
        self._tools_base: list = []
        self.thinker_end_proposed = 0
        self._dtmf_t = 0.0
        self._in_pause, self._heard_any = False, False
        self._pending_page: Optional[str] = None
        self._page_t = self._force_t = time.monotonic()

    # ---- live callbacks -------------------------------------------------
    def _handlers(self) -> Handlers:
        return Handlers(on_created=self._on_created, on_audio_start=self._on_audio_start, on_audio=self._on_audio,
                        on_audio_stop=self._on_audio_stop, on_transcript=self._on_transcript,
                        on_transcript_delta=self._on_transcript_delta,
                        on_function_call=self._on_tool, on_reconnect=self._on_reconnect,
                        on_error=self._on_error, on_end=self._on_end)

    async def _on_created(self, iid: str):
        self.store.event(f"interaction.created {iid} key={self.live.key_id or '-'}")

    def _caller_recent(self) -> bool:
        return self.caller_meter.spoke_within(time.monotonic(), self.opts.yield_window_s)

    def _on_audio_start(self, sid: str):
        if self.playout.playing and self.playout.playing != sid:
            self.playout.server_boundary(self.playout.playing, self._caller_recent())
        self.store.event(f"audio.start {sid}")

    def _on_audio(self, sid: str, pcm24: bytes):
        self.playout.push(sid, self.down_rs.process(pcm24))
        self._last_push_t = time.monotonic()

    def _on_audio_stop(self, sid: str):
        self.playout.end_stream(sid)
        if sid == self.playout.playing:
            self.playout.server_boundary(sid, self._caller_recent())
        self.store.event(f"audio.stop {sid} depth={self.playout.depth_ms()}ms")

    def _on_transcript_delta(self, source: str, tid: str, text: str):
        if self.thinker is not None:
            self.thinker.feed("caller" if source == "user" else "agent", tid, text, False)

    def _on_transcript(self, source: str, tid: str, text: str):
        role = "caller" if source == "user" else "agent"
        now = self.store.ms()
        self.store.transcript(role, text, self._tr_start.pop(tid, now), now)
        if self.thinker is not None:
            self.thinker.feed(role, tid, text, True)
        if role == "agent" and FAREWELL.search(text or ""):
            self._farewell_t = time.monotonic()
        elif role == "caller" and (text or "").strip():
            if FAREWELL.search(text or ""):
                self._caller_bye = True     # both said goodbye: end soon (the model rarely calls end_call)
            else:
                self._farewell_t = None     # the caller kept talking after a goodbye: not the end
                self._caller_bye = False

    async def _on_tool(self, cid: str, name: str, args: dict) -> dict:
        self.store.event(f"tool {name} {args}")
        if name == "end_call":
            self._end_call_requested = True
            asyncio.create_task(self._end_after_playout("agent_end"))
            return {"ok": True}
        if name == "send_dtmf":
            digits = re.sub(r"[^0-9*#]", "", str(args.get("digits", "")))[:32]
            if self.send_dtmf and digits:
                await self.send_dtmf(digits)
            return {"ok": bool(digits), "sent": digits}
        if name == "take_message":
            msg = {k: args.get(k) for k in ("caller_name", "message", "callback_number", "urgent")}
            self.messages.append(msg)
            self.store.note(f"message: {msg}")
            return {"ok": True, "status": "saved; it will be passed on"}
        if name == "save_note":
            self.store.note(str(args.get("text", ""))[:2000])
            return {"ok": True}
        return {"error": f"unknown tool {name}"}

    async def _on_reconnect(self):
        self.store.event("requires_reconnection")
        if self.reopen is None:
            return
        pin, iid = self.live.key_id, self.live.interaction_id
        try:
            new = await asyncio.wait_for(self.reopen(pin), self.opts.reconnect_wait_s)
            new.h = self._handlers()
            new.interaction_id = iid
            await new.connect_existing()
            old, self.live = self.live, new
            await old.close()
            self.store.event("reconnected")
        except Exception as e:
            self.store.event(f"reconnect failed: {e}")
            self._finish_soon("error")

    def _on_error(self, err: dict):
        self.store.event(f"live error {err}")

    def _on_end(self, t: str, ev: dict):
        self.store.event(t)

    # ---- end handling ---------------------------------------------------
    def _finish_soon(self, cause: str):
        if not self.end_cause:
            self.end_cause = cause
        self.ending.set()

    async def _end_after_playout(self, cause: str, cancel_on_caller: bool = False):
        """End only after the goodbye is played: queue empty AND no model audio for 0.8 s (deadline 10 s)."""
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if cancel_on_caller and self.caller_meter.speaking:
                self.store.event(f"{cause} cancelled: the caller spoke")
                return
            if self.playout.depth_ms() == 0 and time.monotonic() - self._last_push_t > 0.8:
                break
            await asyncio.sleep(0.05)
        t_end = time.monotonic() + 1.0   # the phone network still carries the last words: wait before hanging up
        while time.monotonic() < t_end:
            if cancel_on_caller and self.caller_meter.speaking:
                self.store.event(f"{cause} cancelled: the caller spoke")
                return
            await asyncio.sleep(0.05)
        self._finish_soon(cause)

    # ---- thinker decisions (event loop, no I/O here; sends run as tasks) --------------------------
    def _on_decision(self, d) -> None:
        if d.message and d.message != (self.messages[0] if self.messages else None):
            self.messages = [d.message]
            self.store.note(f"thinker message: {d.message}")
        self.task_status = d.task_status or self.task_status
        self.task_result = d.task_result or self.task_result
        self.store.event(f"thinker {d.ms} ms action={d.action}{' hint' if d.hint else ''}")
        now = time.monotonic()
        if d.action == "end_call" and not self.ending.is_set() and not self._end_call_requested:
            if not self.caller_meter.spoke_within(now, 1.2):
                self._end_call_requested = True
                self.thinker_end_proposed += 1
                self.store.event(f"thinker end_call: {d.end_reason[:80]}")
                task = asyncio.create_task(self._end_after_playout("thinker_end", cancel_on_caller=True))
                task.add_done_callback(lambda t: setattr(self, "_end_call_requested", self.ending.is_set()))
        elif d.action == "send_dtmf" and self.direction == "outbound" and self.send_dtmf:
            digits = re.sub(r"[^0-9*#]", "", d.dtmf)[:8]
            if digits and now - self._dtmf_t > 2:
                self._dtmf_t = now
                asyncio.create_task(self.send_dtmf(digits))
                self.store.event(f"thinker dtmf {digits}")
        # Thought page (Sajjad, 2026-12-21): only for a NEW thought, or at least every 10 s; it is held and
        # injected at the start of the next silence (see the tick loop).
        ch = getattr(getattr(self.thinker, "cfg", None), "hint_channel", "none")
        if d.hint and ch != "none" and (d.hint != self._hint_last or now - self._page_t >= 10):
            self._pending_page = d.hint

    def _flush_page(self, now: float) -> None:
        ch = getattr(getattr(self.thinker, "cfg", None), "hint_channel", "none")
        if not self._pending_page or ch == "none":
            return
        text, self._pending_page = self._pending_page, None
        self._hint_last, self._hint_t, self._page_t = text, now, now
        if self._hint_task and not self._hint_task.done():
            self._hint_task.cancel()
        self._hint_task = asyncio.create_task(self._send_hint(ch, text))

    async def _send_hint(self, channel: str, text: str) -> None:
        try:
            self._hint_n += 1
            if channel == "tools":
                await self.live.update_tools(self._tools_base + [agent_tools.owner_notes(text)])
            elif channel == "result":
                await self.live.function_result(f"note-{self._hint_n}", "owner_notes", {"note": text})
            elif channel == "video":
                from ..agent.notepad import render_jpeg
                m = self.messages[0] if self.messages else {}
                facts = [f"{k}: {m[k]}" for k in ("caller_name", "message") if m.get(k)]
                if self.direction == "outbound" and self.task:
                    facts.append(f"task ({self.task_status}): {self.task[:80]}")
                jpg = render_jpeg(text, facts)
                for _ in range(2):            # two frames 0.3 s apart (three frames over 3 s passed the test)
                    await self.live.send_video_frame(jpg)
                    await asyncio.sleep(0.3)
            self.store.event(f"hint {channel} {len(text)} chars")
        except asyncio.CancelledError:
            pass
        except Exception as e:
            self.store.event(f"hint {channel} failed: {e}")

    # ---- main -----------------------------------------------------------
    async def run(self) -> dict:
        self.live.h = self._handlers()
        tools = agent_tools.declarations(self.agent.tools, open_inbound="*" in self.agent.allowed_callers)
        ch = getattr(getattr(self.thinker, "cfg", None), "hint_channel", "none") if self.thinker else "none"
        self._tools_base = list(tools)
        if ch in ("tools", "result"):
            tools = tools + [agent_tools.owner_notes("")]
        prompt = build_prompt(self.agent, self.direction, self.other, self.task, hint_channel=ch, plan=self.plan)
        pump = asyncio.create_task(self.conn.pump())
        sender = asyncio.create_task(self._uplink_sender())
        max_s = 60 * (self.opts.max_minutes or self.agent.max_minutes)
        t0 = time.monotonic()
        next_t = t0
        last_any_speech = t0
        next_stat = t0 + 1.0
        think = asyncio.create_task(self.thinker.run()) if self.thinker is not None else None
        try:
            try:
                await self.live.create(prompt, tools)
                self.store.event("interaction.create sent")
                self.created = True   # Duplex needs the audio stream right away; never hold it for interaction.created
            except Exception as e:
                self.store.event(f"create failed: {e}")
                self._finish_soon("live_failed")
            while not self.ending.is_set():
                now = time.monotonic()
                late = now - next_t
                if late * 1000 > self.stats["worst_tick_late_ms"]:
                    self.stats["worst_tick_late_ms"] = int(late * 1000)
                if late > 0.1:      # more than 100 ms late: resync, never burst
                    next_t = now
                # downlink: exactly one frame to Asterisk
                down = self.playout.pop()
                await self.conn.send_audio(down)
                # uplink: Asterisk delivers frames in bursts. Take one per tick, two while a backlog exists
                # (catch up without losing the caller's words); drop only above 25 frames (500 ms).
                while self.conn.frames.qsize() > 25:
                    self.conn.frames.get_nowait()
                    self.stats["uplink_frame_drops"] += 1
                ups = []
                for _ in range(2 if self.conn.frames.qsize() > 3 else 1):
                    try:
                        ups.append(self.conn.frames.get_nowait())
                    except asyncio.QueueEmpty:
                        break
                if not ups:
                    ups = [SILENCE]
                    self.stats["uplink_silence_fills"] += 1
                up = ups[-1]
                self.rec.write(ups[0], down)
                for extra in ups[1:]:
                    self.rec.write(extra, SILENCE)
                was_caller = self.caller_meter.speaking
                c_sp = self.caller_meter.feed(up, now)
                a_sp = self.agent_meter.feed(down, now)
                if was_caller and not c_sp:
                    self._await_reply_since = now
                if a_sp and self._await_reply_since is not None:
                    self.latency_ms.append(int((now - self._await_reply_since) * 1000))
                    self._await_reply_since = None
                if c_sp or a_sp:
                    last_any_speech = now
                    self._in_pause = False
                elif (not self._in_pause and self.thinker is not None and self._heard_any
                      and now - last_any_speech > 0.3):
                    self._in_pause = True            # silence starts: inject a held page, and think again
                    self._flush_page(now)
                    self.thinker.pause()
                if self._in_pause and self._pending_page:
                    self._flush_page(now)            # a page that became ready during this silence
                if (self.thinker is not None and self._heard_any and now - self._page_t >= 10
                        and now - self._force_t >= 10 and not self._pending_page):
                    self._force_t = now              # no new thought for 10 s: ask for one
                    self.thinker.pause()
                if c_sp or a_sp:
                    self._heard_any = True
                self.chunk += b"".join(ups)
                if len(self.chunk) >= FRAME_BYTES * (self.opts.uplink_chunk_ms // 20):
                    # The resampler can return uneven sizes: send exact chunks only
                    # (an empty "data" is rejected by the server with 1007 invalid argument).
                    self.up_buf += self.up_rs.process(self.chunk)
                    self.chunk = b""
                    n16 = 32 * self.opts.uplink_chunk_ms
                    while len(self.up_buf) >= n16:
                        pcm16, self.up_buf = self.up_buf[:n16], self.up_buf[n16:]
                        if self.created:
                            if self.uplink_q.qsize() >= self.opts.uplink_q_max:
                                self.uplink_q.get_nowait()
                                self.stats["uplink_q_drops"] += 1
                            self.uplink_q.put_nowait(pcm16)
                if now >= next_stat:   # one line per second: queue depths and counters (spec M3)
                    next_stat = now + 1.0
                    self.store.event(f"stat depth={self.playout.depth_ms()} maxdepth={self.playout.max_depth_ms} "
                                     f"upq={self.uplink_q.qsize()} fills={self.stats['uplink_silence_fills']} "
                                     f"drops={self.stats['uplink_frame_drops']}+{self.conn.drops} "
                                     f"late={self.stats['worst_tick_late_ms']}")
                    agg: dict = {}
                    for reason, ms in self.playout.events:
                        agg[reason] = agg.get(reason, 0) + ms
                    for reason, ms in agg.items():
                        self.store.event(f"playout {reason} {ms} ms")
                    self.playout.events.clear()
                # end conditions
                if self.conn.closed.is_set():
                    self._finish_soon("caller_hangup")
                elif now - t0 > max_s:
                    self._finish_soon("max_time")
                elif now - last_any_speech > self.agent.idle_hangup_s:
                    self._finish_soon("idle")
                elif (self._farewell_t and not self._end_call_requested and self.playout.depth_ms() == 0
                      and now - last_any_speech > (1.2 if self._caller_bye else self.opts.farewell_silence_s)):
                    self._finish_soon("agent_end_inferred")
                elif self.live.ended.is_set() and not self.ending.is_set():
                    self._finish_soon("error")
                next_t += TICK
                await asyncio.sleep(max(0.0, next_t - time.monotonic()))
        finally:
            if think is not None:
                think.cancel()
                try:
                    await self.thinker.close()
                except Exception:
                    pass
            sender.cancel()
            if not self.conn.closed.is_set():
                await self.conn.hangup()
            try:
                await self.live.complete()
            except Exception as e:
                self.store.event(f"complete failed: {e}")
            if not (self.live.usage.get("usage") or {}).get("total_audio_seconds") and self.created:
                self.store.event("warning: no interaction.completed usage received")
            pump.cancel()
            self.rec.close()
        meta = {
            "direction": self.direction, "other": self.other, "agent": self.agent.name, "task": self.task,
            "model": self.live.cfg.model, "answered_at": self.t_answer.isoformat(timespec="seconds"),
            "ended_at": datetime.now().isoformat(timespec="seconds"), "end_cause": self.end_cause,
            "seconds": round(time.monotonic() - t0, 1), "interaction_id": self.live.interaction_id,
            "playout_policy": self.playout.policy, "yield_flushes": self.playout.yield_flushes,
            "dropped_ms": self.playout.dropped_ms, "trims": self.playout.trims,
            "uplink_chunks": self.chunks_sent, "latency_ms": self.latency_ms, "usage": self.live.usage,
            "silence_dropped_ms": self.playout.silence_dropped_ms, "max_depth_ms": self.playout.max_depth_ms,
            "audiosocket_drops": self.conn.drops, "messages": self.messages, **self.stats,
            "task_status": self.task_status, "task_result": self.task_result,
            "thinker": ({**self.thinker.summary(), "end_proposed": self.thinker_end_proposed,
                         "hints_sent": self._hint_n} if self.thinker is not None else None),
        }
        try:
            self.store.finish(meta)
        except Exception as e:
            log.warning("could not write call.json: %s", e)
        return meta

    async def _uplink_sender(self):
        """Sends every chunk in order; a send failure is logged, the clock keeps running."""
        while True:
            c = await self.uplink_q.get()
            try:
                await self.live.append_audio(c)
                self.chunks_sent += 1
            except Exception as e:
                self.stats["uplink_send_failures"] += 1
                if self.stats["uplink_send_failures"] == 1:
                    self.store.event(f"uplink send failed: {e}")
                await asyncio.sleep(0.05)
