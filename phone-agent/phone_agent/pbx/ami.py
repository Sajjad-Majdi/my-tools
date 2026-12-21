"""Minimal asyncio Asterisk Manager Interface client (spec D3). 127.0.0.1 only."""
from __future__ import annotations

import asyncio
import itertools
import logging
from typing import Callable, Optional

log = logging.getLogger("phone_agent.ami")


class AMI:
    def __init__(self, host: str = "127.0.0.1", port: int = 15038):
        self.host, self.port = host, port
        self.r: Optional[asyncio.StreamReader] = None
        self.w: Optional[asyncio.StreamWriter] = None
        self._ids = itertools.count(1)
        self._wait: dict[str, asyncio.Future] = {}
        self.listeners: list[Callable[[dict], None]] = []
        self._task: Optional[asyncio.Task] = None
        self.booted = asyncio.Event()   # set on the FullyBooted event (sent at login once boot is done)

    async def connect(self, user: str, secret: str, timeout: float = 10.0) -> None:
        self.r, self.w = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), timeout)
        await self.r.readline()  # banner
        self._task = asyncio.create_task(self._loop())
        res = await self.action("Login", Username=user, Secret=secret, Events="on")
        if res.get("Response") != "Success":
            raise RuntimeError("AMI login failed")

    async def action(self, name: str, timeout: float = 10.0, **fields) -> dict:
        aid = f"pa-{next(self._ids)}"
        fut = asyncio.get_running_loop().create_future()
        self._wait[aid] = fut
        lines = [f"Action: {name}", f"ActionID: {aid}"]
        for k, v in fields.items():
            if isinstance(v, (list, tuple)):
                lines += [f"{k}: {x}" for x in v]
            else:
                lines.append(f"{k}: {v}")
        self.w.write(("\r\n".join(lines) + "\r\n\r\n").encode())
        await self.w.drain()
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._wait.pop(aid, None)

    async def _loop(self) -> None:
        msg: dict = {}
        try:
            while True:
                line = await self.r.readline()
                if not line:
                    break
                s = line.decode(errors="replace").rstrip("\r\n")
                if s == "":
                    if msg:
                        self._dispatch(msg)
                    msg = {}
                    continue
                if ": " in s:
                    k, v = s.split(": ", 1)
                    msg[k] = v
        except (ConnectionError, asyncio.CancelledError):
            pass

    def _dispatch(self, msg: dict) -> None:
        aid = msg.get("ActionID", "")
        if "Response" in msg and aid in self._wait and not self._wait[aid].done():
            self._wait[aid].set_result(msg)
            return
        if msg.get("Event") == "FullyBooted":
            self.booted.set()
        if "Event" in msg:
            for cb in list(self.listeners):
                try:
                    cb(msg)
                except Exception as e:  # a listener must never kill the reader
                    log.warning("AMI listener failed: %s", e)

    async def originate(self, number: str, call_uuid: str, timeout_ms: int = 45000) -> dict:
        return await self.action("Originate", Channel=f"PJSIP/{number}@asiatech", Context="pa-bridge", Exten="s",
                                 Priority=1, Async="true", Timeout=timeout_ms, Variable=f"PA_UUID={call_uuid}")

    async def originate_local(self, local_exten: str, call_uuid: str, variables: dict | None = None) -> dict:
        v = [f"PA_UUID={call_uuid}"] + [f"{k}={x}" for k, x in (variables or {}).items()]
        return await self.action("Originate", Channel=f"Local/{local_exten}@pa-test", Context="pa-bridge", Exten="s",
                                 Priority=1, Async="true", Variable=v)

    async def redirect(self, channel: str) -> dict:
        return await self.action("Redirect", Channel=channel, Context="pa-bridge", Exten="s", Priority=1)

    async def hangup(self, channel: str) -> dict:
        return await self.action("Hangup", Channel=channel)

    async def play_dtmf(self, channel: str, digits: str) -> None:
        for d in digits:
            await self.action("PlayDTMF", Channel=channel, Digit=d)
            await asyncio.sleep(0.25)

    async def close(self) -> None:
        try:
            await self.action("Logoff", timeout=2)
        except Exception:
            pass
        if self.w:
            self.w.close()
        if self._task:
            self._task.cancel()
