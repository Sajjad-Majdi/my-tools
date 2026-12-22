"""Always-on mode (`pa answer`): stay registered, answer incoming calls with an agent, place outbound calls on request.

- Incoming: the dialplan rings PA_RING seconds, then bridges to us. One call at a time; a second caller gets 486.
- After each incoming call the owner gets a Telegram message (notify.py): who called and what they want.
- Outbound while running: `pa call ...` sends the request to the control port (127.0.0.1, ports.control).
- data/daemon-status.json is rewritten every 30 s (heartbeat for a monitor).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import time
from datetime import datetime

from . import config as C
from . import notify
from .agent import spec as agent_spec
from .audio import audiosocket
from .call.session import CallSession
from .call.store import CallStore
from .live.client import LiveSession
from .live.keys import KeyBook, open_live
from .agent.thinker import ThinkerConfig, post_call
from .runner import CallRouter, Job, agent_dirs, call_opts, live_cfg, make_thinker, place_call

log = logging.getLogger("phone_agent.daemon")


class Daemon:
    def __init__(self, cfg: dict, agent_name: str):
        self.cfg = cfg
        self.agent = agent_spec.find(agent_name, agent_dirs(cfg))
        self.router = CallRouter()
        self.busy = asyncio.Lock()
        self.active = ""
        self.registered = "starting"
        self.calls_today: list[float] = []
        self.max_per_day = int(C.get(cfg, "answer.max_per_day", 20))
        self.status_path = C.data_dir(cfg) / "daemon-status.json"
        self.stop = asyncio.Event()
        self.media_nets: list[str] = list(C.get(cfg, "sip.media_nets", []) or [])
        self._route_said = ""
        # load scipy and Pillow now: at the first call they cost 0.9 s of silence before the greeting
        from .agent import notepad
        from .audio.resample import StreamResampler
        StreamResampler(8000, 16000).process(b"\0" * 320)
        try:
            notepad.render_jpeg("ready")
        except ImportError:
            pass
        self.keys = KeyBook(C.data_dir(cfg) / "live-keys.json")
        self.keys.refresh(C.get(cfg, "live.base_url"), C.get(cfg, "live.auth_header", "x-goog-api-key"),
                          C.env_value(cfg, "live.token_env") or "")

    # ---- incoming ---------------------------------------------------------
    def _on_event(self, ev: dict):
        if ev.get("Event") == "UserEvent" and ev.get("UserEvent") == "PAInbound":
            u, caller = ev.get("PAUUID", ""), ev.get("Caller", "")
            if u and u != "none":
                log.info("incoming call from %s", caller)
                # open the model socket during the ring (~1-2 s saved), so the greeting comes first
                pre = asyncio.ensure_future(self._open_live())
                self._route_task = asyncio.ensure_future(self._media_route())
                self.router.handlers[u] = lambda conn, c=caller, p=pre: self._inbound(conn, c, p)
                asyncio.ensure_future(self._missed_watch(u, caller, pre))
        if ev.get("Event") == "Registry":
            self.registered = ev.get("Status", self.registered)
            log.info("registration: %s", self.registered)

    async def _media_route(self) -> None:
        """Sound comes from another address of the provider than SIP: keep that whole network off a running VPN."""
        try:
            if not self.media_nets:
                ip = await asyncio.to_thread(socket.gethostbyname, C.get(self.cfg, "sip.host"))
                self.media_nets = [ip.rsplit(".", 1)[0] + ".0/24"]
            p = await asyncio.create_subprocess_exec("sudo", "-n", "/usr/local/sbin/pa-media-route", *self.media_nets,
                                                     stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            out = (await asyncio.wait_for(p.communicate(), 5))[0].decode("utf-8", "replace").strip()
            if out and out != self._route_said:
                log.info("media route: %s", out[:200])
            self._route_said = out
        except Exception as e:
            log.info("media route not set: %s", e)

    async def _missed_watch(self, u: str, caller: str, pre) -> None:
        """Hung up during the ring: close the pre-opened model socket and tell the owner about the missed call."""
        await asyncio.sleep(self.agent.ring_seconds + 12)
        if self.router.handlers.pop(u, None) is None:
            return   # the call was answered
        try:
            live = await asyncio.wait_for(pre, 1) if not pre.done() else pre.result()
            await live.close()
        except Exception:
            pass
        log.info("missed call from %s (hung up while ringing)", caller)
        import html, time as _t
        text = (f"<b>تماس بی‌پاسخ با خط خونه:</b>\nشماره: {html.escape(caller or 'نامشخص')}\n"
                f"ساعت: {_t.strftime('%H:%M')}\nقبل از جواب دادن منشی قطع کرد.")
        await asyncio.to_thread(notify.send, self.cfg, text)

    async def _open_live(self) -> LiveSession:
        return await open_live(live_cfg(self.cfg, self.agent), self.keys)

    async def _ready_live(self, pre, store: CallStore) -> LiveSession:
        """The socket opened during the ring, or a new one when that failed or was closed meanwhile."""
        try:
            live = await pre if pre is not None else await self._open_live()
            if not live.ended.is_set():
                return live
        except Exception as e:
            store.event(f"live open failed: {e}")
        return await self._open_live()

    async def _inbound(self, conn: audiosocket.AudioSocketConn, caller: str, pre=None):
        now = time.time()
        self.calls_today = [t for t in self.calls_today if now - t < 86400]
        if len(self.calls_today) >= self.max_per_day or self.busy.locked():
            await conn.hangup()
            return
        self.calls_today.append(now)
        async with self.busy:
            self.active = "inbound"
            store = CallStore(C.data_dir(self.cfg), "inbound")
            # the call starts at once with the recorded greeting; the model joins when its socket is open
            sess = CallSession(conn, LiveSession(live_cfg(self.cfg, self.agent)), self.agent, store, "inbound", caller,
                               "", call_opts(self.cfg, None), live_ready=self._ready_live(pre, store))
            sess.keys = self.keys
            sess.thinker = make_thinker(self.cfg, self.agent, "inbound", "", store, sess._on_decision)
            meta: dict = {}
            try:
                meta = await sess.run()
            except Exception as e:
                log.exception("inbound call failed")
                meta = {"end_cause": "error", "error": str(e), "messages": sess.messages}
            finally:
                self.active = ""
            meta["caller"] = caller
            # after the call: exact transcript + message from the audio (best source), at most ~2 minutes
            tok = C.env_value(self.cfg, "live.token_env") or ""
            try:
                pc = await asyncio.wait_for(asyncio.to_thread(
                    post_call, ThinkerConfig.from_cfg(self.cfg), C.get(self.cfg, "live.base_url"),
                    C.get(self.cfg, "live.auth_header", "x-goog-api-key"), tok, store.dir), 150)
            except asyncio.TimeoutError:
                pc = None
            if pc and any((pc.get("message") or {}).get(k) for k in ("caller_name", "message")):
                meta["messages"] = [pc["message"]]
                meta["summary"] = pc.get("summary", "")
                meta["post_model"] = pc.get("model")
                try:
                    (store.dir / "call.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                except OSError:
                    pass
            if not meta.get("messages"):   # neither pass gave a message: read it from the live transcript
                summ = await asyncio.to_thread(notify.summarize, self.cfg, store.dir)
                if summ:
                    meta["messages"] = [summ]
            ok = await asyncio.to_thread(notify.send, self.cfg, notify.inbound_text(caller, meta, store.dir))
            store_note = "sent" if ok else "kept for retry"
            log.info("call from %s ended (%s); Telegram notice %s", caller, meta.get("end_cause"), store_note)

    # ---- control port -----------------------------------------------------
    async def _control(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            req = json.loads((await asyncio.wait_for(reader.readline(), 5)).decode() or "{}")
            if req.get("cmd") == "status":
                res = self._status()
            elif req.get("cmd") == "call":
                if self.busy.locked():
                    res = {"end_cause": "busy", "error": "another call is in progress"}
                else:
                    async with self.busy:
                        self.active = "outbound"
                        try:
                            res = await place_call(self.cfg, self.job, self.router, req["number"],
                                                   req["agent"], req.get("task", ""), req.get("max_min"))
                        except Exception as e:
                            res = {"end_cause": "error", "error": str(e)}
                        finally:
                            self.active = ""
            else:
                res = {"error": "unknown command"}
        except Exception as e:
            res = {"error": str(e)}
        writer.write((json.dumps(res, ensure_ascii=False) + "\n").encode())
        await writer.drain()
        writer.close()

    def _status(self) -> dict:
        return {"pid": os.getpid(), "registered": self.registered, "active_call": self.active,
                "agent": self.agent.name, "calls_last_24h": len(self.calls_today),
                "updated": datetime.now().isoformat(timespec="seconds")}

    async def _heartbeat(self):
        while not self.stop.is_set():
            await self._media_route()
            out = await self.job.ast.cli("pjsip show registrations")
            line = next((x for x in out.splitlines() if "asiatech-reg" in x), "")
            for s in ("Registered", "Rejected", "Unregistered"):
                if s in line:
                    self.registered = s
            if self.job.ast.proc is not None and self.job.ast.proc.returncode is not None:
                self.registered = "asterisk_died"
                self.stop.set()
            self.status_path.write_text(json.dumps(self._status(), ensure_ascii=False), encoding="utf-8")
            try:
                await asyncio.wait_for(self.stop.wait(), 30)
            except asyncio.TimeoutError:
                pass

    async def run(self) -> int:
        import signal
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):   # clean stop: unregister, then stop Asterisk
            try:
                loop.add_signal_handler(sig, self.stop.set)
            except (NotImplementedError, RuntimeError):
                pass
        ports = self.cfg["ports"]
        srv = await audiosocket.serve("127.0.0.1", int(ports["audiosocket"]), self.router.on_call)
        ctl = await asyncio.start_server(self._control, "127.0.0.1", int(ports.get("control", 19093)))
        try:
            async with Job(self.cfg, register=True, daemon=True, ring_s=self.agent.ring_seconds) as job:
                self.job = job
                job.keys = self.keys
                job.ami.listeners.append(self._on_event)
                print(f"answering as '{self.agent.name}'; registration {self.registered}", flush=True)
                await self._heartbeat()
        finally:
            srv.close()
            ctl.close()
            self.status_path.write_text(json.dumps({**self._status(), "registered": "stopped"}), encoding="utf-8")
        return 0 if self.registered != "asterisk_died" else 1


async def control_request(cfg: dict, req: dict, timeout: float | None = None) -> dict | None:
    """Send one request to a running daemon. None when no daemon listens."""
    try:
        r, w = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", int(cfg["ports"].get("control", 19093))), 2)
    except (OSError, asyncio.TimeoutError):
        return None
    w.write((json.dumps(req) + "\n").encode())
    await w.drain()
    line = await asyncio.wait_for(r.readline(), timeout)
    w.close()
    return json.loads(line.decode() or "{}")
