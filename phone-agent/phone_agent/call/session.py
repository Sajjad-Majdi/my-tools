"""One call: AudioSocket <-> Gemini Live Duplex, driven by a 20 ms master clock (spec 3.2-3.8).

Duplex rule (D9): caller audio always flows to the model and model audio always flows to the caller.
Nothing here pauses, mutes or replaces caller audio, and input.audio.stop is never sent.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Awaitable, Callable, Optional

from ..agent import tools as agent_tools
from ..agent.spec import Agent, build_prompt, pick_clips
from ..audio.audiosocket import FRAME_BYTES, AudioSocketConn
from ..audio.levels import SpeechMeter, dbfs
from ..audio.playout import SILENCE, Playout
from ..audio.recorder import Recorder
from ..audio.resample import StreamResampler
from ..live.client import Handlers, LiveSession
from ..live.warm import Warm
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
    page_quiet_s: float = 0.8        # a thought page waits until the caller has been quiet this long ...
    page_open_max_s: float = 2.5     # ... and his sentence is final (or he has been quiet this much longer)
    greet_wait_s: float = 1.0        # no live greeting this long after the answer: the recorded one plays
    clip_lead_ms: int = 250          # silence before the greeting: the phone network cuts the first moment
    waster_min_s: float = 15.0       # no warning to a time-waster before this second of the call ...
    waster_hold_s: float = 8.0       # ... and only when the thinker has said so for this long
    warned_wait_s: float = 5.0       # time the caller gets after the warning
    clip_wait_s: float = 6.0         # a warning or goodbye waits at most this long for a pause


def voice_setup(agent: Agent, direction: str, other: str = "", task: str = "", thinker: bool = False,
                hint_channel: str = "none", plan: str = "", live_greeting: bool = False) -> tuple[str, list, list]:
    """(prompt, tools, tools without the note tool) for one call."""
    # with a thinker the voice model gets no tools: it notes the message, presses keys and ends the call itself
    base = [] if thinker else agent_tools.declarations(agent.tools, open_inbound="*" in agent.allowed_callers)
    tools = base + [agent_tools.owner_notes("")] if hint_channel in ("tools", "result") else list(base)
    prompt = build_prompt(agent, direction, other, task, hint_channel=hint_channel, plan=plan, tools=bool(tools),
                          live_greeting=live_greeting)
    return prompt, tools, list(base)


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
    keys: Optional[object] = None           # live.keys.KeyBook: skips keys whose daily limit is used up
    plan: str = ""                          # outbound call plan from the thinker model
    live_ready: Optional[Callable[[], Awaitable[LiveSession]]] = None   # opens the socket: `live` is a placeholder until then
    warm: Optional[Warm] = None             # the session that started while the phone rang: the model greets live

    def __post_init__(self):
        self.agent = pick_clips(self.agent)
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
        self._in_pause, self._heard_any, self._heard_agent = False, False, False
        self._switching, self._switches, self._setup = False, 0, ("", [])
        self._pending_page: Optional[str] = None
        self._caller_open = False       # the caller's current sentence has no final transcript yet
        self._page_t = self._force_t = time.monotonic()
        self._clip: deque[bytes] = deque()      # a recorded sentence being played; the voice model is muted meanwhile
        self._clip_name, self._clip_end_t, self._mute_until = "", 0.0, 0.0
        self._want_clip, self._want_t = "", 0.0
        self._close_cause = ""                  # the goodbye is wanted or playing: the call ends after it
        self._waster_t: Optional[float] = None
        self._warned = False
        self._skip_until = 0.0
        self._greet_t: Optional[float] = None   # until then the live greeting may start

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
        self._heard_agent = True
        if self._greet_t is not None and self.playout.depth_ms() == 0 and dbfs(pcm24) < -50.0:
            return                              # silence before the first word: do not wait through it
        self.playout.push(sid, self.down_rs.process(pcm24))
        self._last_push_t = time.monotonic()

    def _on_audio_stop(self, sid: str):
        self.playout.end_stream(sid)
        if sid == self.playout.playing:
            self.playout.server_boundary(sid, self._caller_recent())
        self.store.event(f"audio.stop {sid} depth={self.playout.depth_ms()}ms")

    def _on_transcript_delta(self, source: str, tid: str, text: str):
        if source == "user" and (text or "").strip():
            self._caller_open = True
        if self.thinker is not None:
            self.thinker.feed("caller" if source == "user" else "agent", tid, text, False)

    def _on_transcript(self, source: str, tid: str, text: str):
        role = "caller" if source == "user" else "agent"
        if role == "caller":
            self._caller_open = False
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
        from ..live.keys import is_quota
        if is_quota(err) and self.keys is not None and not self._heard_agent and not self._switching:
            self.keys.refused(self.live.key_id, str(err))
            if self._switches < 4 and self.keys.free():
                self._switching = True
                self._switches += 1
                self._switch_task = asyncio.create_task(self._switch_key())
            else:
                self._finish_soon("no_quota")

    async def _switch_key(self):
        """The key's daily limit is used up (refused right after create): start again on another key."""
        from ..live.keys import open_live
        old = self.live
        try:
            new = await open_live(old.cfg, self.keys)
            new.h = self._handlers()
            self.live = new
            await new.create(*self._setup)
            self.keys.started(new.key_id)
            self.store.event(f"switched to key {new.key_id or '-'}")
        except Exception as e:
            self.store.event(f"key switch failed: {e}")
        finally:
            self._switching = False
            await old.close()

    def _on_end(self, t: str, ev: dict):
        self.store.event(t)

    # ---- end handling ---------------------------------------------------
    def _finish_soon(self, cause: str):
        if not self.end_cause:
            self.end_cause = cause
        self.ending.set()

    async def _end_after_playout(self, cause: str, cancel_on_caller: bool = False):
        """End only after the goodbye is played: 0.8 s without agent speech (deadline 10 s)."""
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if cancel_on_caller and self.caller_meter.speaking:
                self.store.event(f"{cause} cancelled: the caller spoke")
                return
            if self._agent_quiet(0.8):
                break
            await asyncio.sleep(0.05)
        t_end = time.monotonic() + 1.0   # the phone network still carries the last words: wait before hanging up
        while time.monotonic() < t_end:
            if cancel_on_caller and self.caller_meter.speaking:
                self.store.event(f"{cause} cancelled: the caller spoke")
                return
            await asyncio.sleep(0.05)
        self._finish_soon(cause)

    def _agent_quiet(self, s: float) -> bool:
        """No agent speech for s seconds. The model sends one endless stream, silence included: the queue never empties."""
        return not self._clip and not self.agent_meter.spoke_within(time.monotonic(), s)

    # ---- recorded sentences and time-wasters (Sajjad, 2026-12-22) ---------------------------------
    def _play_clip(self, name: str, lead_ms: int = 0) -> bool:
        pcm = self.agent.clips.get(name)
        if not pcm:
            return False
        pcm = SILENCE * (lead_ms // 20) + pcm
        self._clip = deque(pcm[i:i + FRAME_BYTES].ljust(FRAME_BYTES, b"\0") for i in range(0, len(pcm), FRAME_BYTES))
        self._clip_name = name
        text, now = self.agent.clip_text.get(name, name), self.store.ms()
        self.store.event(f"clip {name}")
        self.store.transcript("agent", text, now, now + len(self._clip) * 20)
        if self.thinker is not None:
            self.thinker.feed("agent", f"clip-{name}-{now}", text, True)
        return True

    def _close(self, cause: str) -> None:
        """End the call politely: the recorded goodbye, then hang up, whatever the caller does. No recording: at once."""
        if self._close_cause:
            return
        if "goodbye" not in self.agent.clips or self.direction != "inbound":
            self._finish_soon(cause)
            return
        self._close_cause = cause
        self._want_clip, self._want_t = "goodbye", time.monotonic()
        self.store.event(f"closing: {cause}")

    def _judge_caller(self, kind: str, now: float, elapsed: float) -> None:
        """Time-waster: one polite warning; if he goes on after it, the goodbye."""
        if self.direction != "inbound" or self._close_cause or self._want_clip or self._clip:
            return
        if kind != "time_waster":
            self._waster_t = None
            return
        if self._warned:
            if now - self._clip_end_t >= self.opts.warned_wait_s and self.caller_meter.last_speech_t > self._clip_end_t:
                self._close("time_waster")
            return
        if self._waster_t is None:
            self._waster_t = now
        if elapsed >= self.opts.waster_min_s and now - self._waster_t >= self.opts.waster_hold_s:
            if "warning" in self.agent.clips:
                self._want_clip, self._want_t = "warning", now
            else:
                self._close("time_waster")

    def _clip_tick(self, model_frame: bytes, now: float) -> bytes:
        """One downlink frame: the recorded sentence when one plays, else the voice model."""
        if self._greet_t is not None:
            if dbfs(model_frame) > -50.0:
                self._greet_t = None
                self.store.event("live greeting")
            elif now >= self._greet_t:
                self._greet_t = None
                if self._play_clip("greeting"):
                    self._skip_until = now + 10     # the model is late: its own greeting must not follow the recorded one
        if now < self._skip_until and not self._clip:
            if self.caller_meter.last_speech_t > self._clip_end_t > 0:
                self._skip_until = 0.0
            elif dbfs(model_frame) > -50.0:
                self._mute_until = now + 0.3
        if self._want_clip and not self._clip:
            pause = self._agent_quiet(0.3) and not self.caller_meter.spoke_within(now, 0.4)
            if pause or now - self._want_t > self.opts.clip_wait_s:
                name, self._want_clip = self._want_clip, ""
                self._play_clip(name)
        if self._clip:
            if dbfs(model_frame) > -50.0:
                self._mute_until = now + 0.3      # the model talks under the clip: mute that sentence to its end
            f = self._clip.popleft()
            if not self._clip:
                self._clip_end_t = now
                if self._clip_name == "warning":
                    self._warned, self._waster_t = True, None
                    self._pending_page = ("I just asked them to say what they need, or I must end the call. "
                                          "Now I listen to their answer.")
                elif self._clip_name == "goodbye":
                    self._mute_until = now + 60
            return f
        if now < self._mute_until:
            if self._clip_name != "goodbye" and dbfs(model_frame) > -50.0 and now - self._clip_end_t < 4.0:
                self._mute_until = now + 0.3
            return SILENCE
        return model_frame

    async def _connect(self, prompt: str, tools: list) -> None:
        """Runs beside the audio clock, so the greeting never waits for the model."""
        if self.warm is not None:
            try:
                await self.warm.ready
                self._setup = self.warm.setup
                self.playout.max_ms = 4000       # what it said during the ring plays whole; pauses in it catch up
                self.live = self.warm.live       # first: a replayed quota error must know its key
                self.warm.hand_over(self._handlers())
                self.created = True
                self.store.event(f"live since the ring {self.warm.times}")
                return
            except Exception as e:
                self.store.event(f"warm start failed: {e}")
                self._greet_t = 0.0
        try:
            if self.live_ready is not None:
                new = await self.live_ready()
                new.h = self._handlers()
                self.live = new
            self._setup = (prompt, tools)
            await self.live.create(prompt, tools)
            if self.keys is not None:
                self.keys.started(self.live.key_id)
            self.store.event("interaction.create sent")
            self.created = True   # Duplex needs the audio stream right away; never hold it for interaction.created
        except Exception as e:
            self.store.event(f"create failed: {e}")
            self._close("live_failed")

    # ---- thinker decisions (event loop, no I/O here; sends run as tasks) --------------------------
    def _on_decision(self, d) -> None:
        if d.message and d.message != (self.messages[0] if self.messages else None):
            self.messages = [d.message]
            self.store.note(f"thinker message: {d.message}")
        self.task_status = d.task_status or self.task_status
        self.task_result = d.task_result or self.task_result
        self.store.event(f"thinker {d.ms} ms action={d.action}{' hint' if d.hint else ''}"
                         f"{' ' + d.caller_kind if d.caller_kind != 'normal' else ''}")
        now = time.monotonic()
        self._judge_caller(d.caller_kind, now, self.store.ms() / 1000)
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
        # Thought page (Sajjad, 2026-12-21): only for a NEW thought, or at least every 10 s; it is held until the
        # caller has finished his turn (2026-12-22: a page in the middle of his sentence made the agent cut in).
        ch = getattr(getattr(self.thinker, "cfg", None), "hint_channel", "none")
        if d.hint and ch != "none" and (d.hint != self._hint_last or now - self._page_t >= 10):
            self._pending_page = d.hint

    def _caller_done(self, now: float) -> bool:
        """The caller has finished his turn: quiet long enough, and his sentence is final or the pause is long."""
        if self.caller_meter.spoke_within(now, self.opts.page_quiet_s):
            return False
        return not self._caller_open or not self.caller_meter.spoke_within(now, self.opts.page_open_max_s)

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
                try:
                    (self.store.dir / f"thought_{self._hint_n:02d}.jpg").write_bytes(jpg)   # what the model saw
                except OSError:
                    pass
                for _ in range(2):            # two frames 0.3 s apart (three frames over 3 s passed the test)
                    await self.live.send_video_frame(jpg)
                    await asyncio.sleep(0.3)
            self.store.event(f"hint {channel}: {text}")
        except asyncio.CancelledError:
            pass
        except Exception as e:
            self.store.event(f"hint {channel} failed: {e}")

    # ---- main -----------------------------------------------------------
    async def run(self) -> dict:
        self.live.h = self._handlers()
        ch = getattr(getattr(self.thinker, "cfg", None), "hint_channel", "none") if self.thinker else "none"
        prompt, tools, self._tools_base = voice_setup(self.agent, self.direction, self.other, self.task,
                                                      self.thinker is not None, ch, self.plan)
        pump = asyncio.create_task(self.conn.pump())
        sender = asyncio.create_task(self._uplink_sender())
        max_s = 60 * (self.opts.max_minutes or self.agent.max_minutes)
        t0 = time.monotonic()
        next_t = t0
        last_any_speech = t0
        next_stat = t0 + 1.0
        think = asyncio.create_task(self.thinker.run()) if self.thinker is not None else None
        connect = asyncio.create_task(self._connect(prompt, tools))
        # the phone network cuts the first moment after the answer: the first word waits for it
        hold = t0 + self.opts.clip_lead_ms / 1000 if self.warm is not None else 0.0
        if self.direction == "inbound":
            if self.warm is not None:
                self._greet_t = t0 + self.opts.greet_wait_s
            else:
                self._play_clip("greeting", self.opts.clip_lead_ms)
        try:
            while not self.ending.is_set():
                now = time.monotonic()
                late = now - next_t
                if late * 1000 > self.stats["worst_tick_late_ms"]:
                    self.stats["worst_tick_late_ms"] = int(late * 1000)
                if late > 0.1:      # more than 100 ms late: resync, never burst
                    next_t = now
                # downlink: exactly one frame to Asterisk
                down = SILENCE if now < hold else self._clip_tick(self.playout.pop(), now)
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
                    self._in_pause = True            # silence starts: think again
                    self.thinker.pause()
                if self._pending_page and self._caller_done(now):
                    self._flush_page(now)            # never in the middle of the caller's turn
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
                if self.warm is not None and now - t0 > 8 and self.playout.max_ms != self.opts.max_ms:
                    self.playout.max_ms = self.opts.max_ms
                # end conditions
                if self.conn.closed.is_set():
                    self._finish_soon("caller_hangup")
                elif self._close_cause:          # the goodbye decides from here on
                    if self._clip_name == "goodbye" and not self._clip and now - self._clip_end_t > 1.0:
                        self._finish_soon(self._close_cause)     # 1 s: the phone network still carries the last words
                elif now - t0 > max_s:
                    self._close("max_time")
                elif now - last_any_speech > self.agent.idle_hangup_s:
                    self._close("idle")
                elif (self._farewell_t and not self._end_call_requested
                      and now - last_any_speech > (1.2 if self._caller_bye else self.opts.farewell_silence_s)):
                    self._finish_soon("agent_end_inferred")
                elif self.live.ended.is_set() and not self._switching and not self.ending.is_set():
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
            connect.cancel()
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
            if self._switching:          # no session yet on the new key: keep the caller's audio in the queue
                await asyncio.sleep(0.02)
                continue
            c = await self.uplink_q.get()
            try:
                await self.live.append_audio(c)
                self.chunks_sent += 1
            except Exception as e:
                self.stats["uplink_send_failures"] += 1
                if self.stats["uplink_send_failures"] == 1:
                    self.store.event(f"uplink send failed: {e}")
                await asyncio.sleep(0.05)
