"""One-shot runners (Linux/WSL): outbound call, inbound answering, live probe.

v1 runs Asterisk only for the job (reg_mode "on_call"): start + register, do the call(s), unregister, stop.
"""
from __future__ import annotations

import asyncio
import logging
import os
import uuid
from pathlib import Path

from . import config as C
from . import guard as G
from .agent import spec as agent_spec
from .audio import audiosocket
from .call.session import CallOptions, CallSession
from .call.store import CallStore, prune
from .live.keys import KeyBook, open_live
from .live.client import LiveConfig, LiveSession
from .pbx.ami import AMI
from .pbx.supervisor import Asterisk

log = logging.getLogger("phone_agent.runner")


def live_cfg(cfg: dict, agent=None) -> LiveConfig:
    tok = C.env_value(cfg, "live.token_env") or ""
    if not tok:
        raise RuntimeError(f"env var {C.get(cfg, 'live.token_env')} is not set")
    return LiveConfig(base_url=C.get(cfg, "live.base_url"), auth_header=C.get(cfg, "live.auth_header"),
                      token=tok, model=C.get(cfg, "live.model"),
                      voice=(agent.voice if agent else ""), language=(agent.language if agent else ""))


def call_opts(cfg: dict, max_min: int | None) -> CallOptions:
    p = cfg.get("playout", {})
    return CallOptions(playout_policy=p.get("policy", "trim"), target_ms=p.get("target_ms", 300),
                       max_ms=p.get("max_ms", 1500), hard_max_ms=p.get("hard_max_ms", 6000),
                       soft_ms=p.get("soft_ms", 600), uplink_chunk_ms=int(C.get(cfg, "live.uplink_chunk_ms", 100)),
                       max_minutes=max_min)


def make_thinker(cfg: dict, agent, direction: str, task: str, store: CallStore, on_decision):
    from .agent.thinker import Thinker, ThinkerConfig
    tc = ThinkerConfig.from_cfg(cfg)
    tok = C.env_value(cfg, "live.token_env") or ""
    if not tc.enabled or not tok:
        return None
    return Thinker(tc, C.get(cfg, "live.base_url"), C.get(cfg, "live.auth_header", "x-goog-api-key"), tok, agent,
                   direction, task, on_decision, store.event)


def agent_dirs(cfg: dict) -> list[Path]:
    root = C.project_root()
    return [root / d for d in C.get(cfg, "agents.dirs", ["local/agents", "agents/examples"])]


async def _wait_registered(ast: Asterisk, timeout: float = 30.0) -> str:
    """Poll the outbound registration state once a second (an AMI event can be missed before login)."""
    deadline = asyncio.get_running_loop().time() + timeout
    st = "timeout"
    while asyncio.get_running_loop().time() < deadline:
        out = await ast.cli("pjsip show registrations")
        for line in out.splitlines():
            if "asiatech-reg" in line:
                for s in ("Registered", "Rejected", "Unregistered"):
                    if s in line:
                        st = s
        if st in ("Registered", "Rejected"):
            return st
        await asyncio.sleep(1.0)
    return st


class Job:
    def __init__(self, cfg: dict, register: bool = True, daemon: bool = False, ring_s: int = 3):
        self.cfg = cfg
        self.register = register
        self.daemon, self.ring_s = daemon, ring_s
        self.run_dir = Path(os.path.expanduser(C.get(cfg, "asterisk.run_dir", "~/.phone-agent/ast")))
        self.ast = Asterisk(cfg, self.run_dir)
        self.ami = AMI("127.0.0.1", int(C.get(cfg, "ports.ami", 15038)))
        self.data = C.data_dir(cfg)

    async def __aenter__(self):
        prune(self.data, int(C.get(self.cfg, "storage.keep_days", 30)))
        exp = int(C.get(self.cfg, "answer.reg_expires", 20) if self.daemon else C.get(self.cfg, "asterisk.reg_expires", 300))
        await self.ast.start(register=self.register, reg_expires=exp,
                             daemon=self.daemon, ring_s=self.ring_s)
        await self.ami.connect("pa", self.ast.ami_secret)
        try:   # AMI comes up before the dialplan and PJSIP finish loading
            await asyncio.wait_for(self.ami.booted.wait(), 30)
        except asyncio.TimeoutError:
            print("warning: no FullyBooted event in 30 s", flush=True)
        await asyncio.sleep(0.5)
        if not self.register:
            return self
        st = await _wait_registered(self.ast)
        print(f"registration: {st}", flush=True)
        if st != "Registered" and not self.daemon:   # the daemon keeps going: Asterisk retries by itself
            await self.__aexit__(None, None, None)
            raise RuntimeError(f"SIP registration failed: {st}")
        return self

    async def __aexit__(self, *exc):
        self.unregistered = None
        if self.register:
            try:
                await self.ami.action("PJSIPUnregister", Registration="asiatech-reg", timeout=5)
                for _ in range(10):
                    await asyncio.sleep(0.5)
                    out = await self.ast.cli("pjsip show registrations")
                    line = next((x for x in out.splitlines() if "asiatech-reg" in x), "")
                    if "Unregistered" in line:
                        self.unregistered = True
                        break
                print(f"unregistered: {self.unregistered}", flush=True)
            except Exception as e:
                print(f"unregister check failed: {e}", flush=True)
        await self.ami.close()
        await self.ast.stop()


class CallRouter:
    """One AudioSocket server for every call: each call registers its UUID and handler first."""

    def __init__(self):
        self.handlers: dict = {}

    async def on_call(self, conn: audiosocket.AudioSocketConn):
        h = self.handlers.pop(conn.call_uuid, None)
        if h is None:
            log.warning("AudioSocket with unknown UUID %s: hung up", conn.call_uuid)
            await conn.hangup()
            return
        await h(conn)


async def place_call(cfg: dict, job: "Job", router: CallRouter, number: str, agent_name: str, task: str = "",
                     max_min: int | None = None) -> dict:
    """Outbound call on a running Job (one-shot or daemon)."""
    agent = agent_spec.find(agent_name, agent_dirs(cfg))
    dec = G.check(number, cfg)
    if not dec:
        raise RuntimeError(f"guard refused {dec.number or number}: {dec.rule} {dec.detail}")
    national = dec.number
    lc = live_cfg(cfg, agent)
    result: dict = {}
    done = asyncio.Event()
    call_uuid = str(uuid.uuid4())
    book = getattr(job, "keys", None)          # the daemon shares its KeyBook
    if book is None:
        book = KeyBook(C.data_dir(cfg) / "live-keys.json")
        await asyncio.to_thread(book.refresh, C.get(cfg, "live.base_url"),
                                C.get(cfg, "live.auth_header", "x-goog-api-key"), C.env_value(cfg, "live.token_env") or "")
    live = LiveSession(lc)
    channel = {}

    async def on_call(conn: audiosocket.AudioSocketConn):
        store = CallStore(C.data_dir(cfg), "outbound", call_uuid.replace("-", ""))
        print(f"answered; folder {store.dir}", flush=True)
        # The model socket is opened at answer: a socket left idle through the ringing may be closed (review H2).
        nonlocal live
        try:
            live = await open_live(lc, book)
        except Exception as e:
            store.event(f"live open failed: {e}")

        async def dtmf(d):
            if channel.get("name"):
                await job.ami.play_dtmf(channel["name"], d)

        async def reopen(pin):
            s = LiveSession(lc)
            await s.open(pin=pin)
            return s

        sess = CallSession(conn, live, agent, store, "outbound", national, task, call_opts(cfg, max_min),
                           send_dtmf=dtmf, reopen=reopen, plan=plan)
        sess.keys = book
        sess.thinker = make_thinker(cfg, agent, "outbound", task, store, sess._on_decision)
        try:
            result.update(await sess.run())
            result["folder"] = str(store.dir)
        finally:
            done.set()

    def on_ev(ev):
        if ev.get("Event") == "OriginateResponse" and ev.get("Response") == "Failure" \
                and call_uuid in ev.get("Variable", "") + ev.get("ActionID", "") + str(ev):
            result.update(end_cause=f"originate_failed reason={ev.get('Reason')}")
            done.set()
        if ev.get("Event") == "Newchannel" and "PJSIP/asiatech" in ev.get("Channel", "") and not channel:
            channel["name"] = ev["Channel"]
        if ev.get("Event") == "UserEvent" and ev.get("UserEvent") == "PAStats" and ev.get("PAUUID") == call_uuid:
            result["rtp"] = {k: ev.get(k) for k in ("rxjitter", "rxploss", "rtt")}
        if ev.get("Event") == "Hangup" and ev.get("Channel") == channel.get("name"):
            result.setdefault("hangup_cause", f"{ev.get('Cause')} {ev.get('Cause-txt')}")

    from .agent.thinker import ThinkerConfig, plan_call
    tok = C.env_value(cfg, "live.token_env") or ""
    plan = await asyncio.to_thread(plan_call, ThinkerConfig.from_cfg(cfg), C.get(cfg, "live.base_url"),
                                   C.get(cfg, "live.auth_header", "x-goog-api-key"), tok, agent, task) if task else ""
    if plan:
        print(f"call plan: {len(plan)} chars", flush=True)
    router.handlers[call_uuid] = on_call
    job.ami.listeners.append(on_ev)
    try:
        G.record_call(cfg)
        r = await job.ami.originate(national, call_uuid)
        print(f"originate: {r.get('Response')} {r.get('Message', '')}", flush=True)
        limit = 60 * (max_min or agent.max_minutes) + 90
        try:
            await asyncio.wait_for(done.wait(), limit)
        except asyncio.TimeoutError:
            result.setdefault("end_cause", "runner_timeout")
        if live.ws is not None and not result.get("interaction_id") and not live.ended.is_set():
            await live.close()
        await asyncio.sleep(1.0)   # let the h-extension PAStats event arrive
    finally:
        router.handlers.pop(call_uuid, None)
        job.ami.listeners.remove(on_ev)
    if result.get("interaction_id"):
        G.record_session(cfg)
    return result


async def outbound(cfg: dict, number: str, agent_name: str, task: str = "", max_min: int | None = None) -> dict:
    """One-shot: start Asterisk, register, call, unregister, stop."""
    router = CallRouter()
    srv = await audiosocket.serve("127.0.0.1", int(C.get(cfg, "ports.audiosocket", 19092)), router.on_call)
    try:
        async with Job(cfg) as job:
            result = await place_call(cfg, job, router, number, agent_name, task, max_min)
        result["unregistered"] = job.unregistered
    finally:
        srv.close()
    return result


async def live_probe(cfg: dict, wav: Path, prompt: str, out_dir: Path) -> Path:
    from .live import probe
    return await probe.run(live_cfg(cfg), prompt, wav, out_dir)


async def selftest(cfg: dict, agent_name: str = "demo-fa", sound: str = "hello-world", tail_s: int = 10) -> dict:
    """No SIP: Asterisk plays a sound into a Local channel bridged to the model (spec S3/S5)."""
    agent = agent_spec.find(agent_name, agent_dirs(cfg))
    lc = live_cfg(cfg, agent)
    result: dict = {}
    done = asyncio.Event()
    call_uuid = str(uuid.uuid4())

    async def on_call(conn):
        if conn.call_uuid != call_uuid:
            await conn.hangup()
            return
        live = LiveSession(lc)
        await live.open()
        store = CallStore(C.data_dir(cfg), "inbound", "selftest" + call_uuid.replace("-", "")[:8])
        sess = CallSession(conn, live, agent, store, "inbound", "selftest", "", call_opts(cfg, 1))
        try:
            result.update(await sess.run())
            result["folder"] = str(store.dir)
        finally:
            done.set()

    srv = await audiosocket.serve("127.0.0.1", int(C.get(cfg, "ports.audiosocket", 19092)), on_call)
    try:
        async with Job(cfg, register=False) as job:
            r = await job.ami.originate_local("play", call_uuid, {"PA_TEST_FILE": sound, "PA_TEST_TAIL": tail_s})
            print(f"originate local: {r.get('Response')} {r.get('Message', '')}", flush=True)
            try:
                await asyncio.wait_for(done.wait(), tail_s + 60)
            except asyncio.TimeoutError:
                result.setdefault("end_cause", "runner_timeout")
    finally:
        srv.close()
    return result
