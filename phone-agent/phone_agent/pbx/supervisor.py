"""Start and stop the private Asterisk instance (spec 1, S2). Linux (WSL) only."""
from __future__ import annotations

import asyncio
import ctypes
import logging
import os
import shutil
import signal
import subprocess
from pathlib import Path

from . import render

log = logging.getLogger("phone_agent.pbx")


def _die_with_parent() -> None:
    """preexec_fn: Asterisk gets SIGTERM when our Python process dies, so no orphan stays registered."""
    try:
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG = 1
    except Exception:
        pass


def stop_old(exe: str, conf: str) -> int:
    """Stop any earlier instance that uses our config (an orphan from a crashed run). Returns how many."""
    subprocess.run([exe, "-C", conf, "-rx", "core stop now"], capture_output=True, timeout=10)
    out = subprocess.run(["pgrep", "-f", f"asterisk .*-C {conf}"], capture_output=True, text=True).stdout.split()
    n = 0
    for pid in out:
        if pid.isdigit() and int(pid) != os.getpid():
            try:
                os.kill(int(pid), signal.SIGKILL)
                n += 1
            except OSError:
                pass
    return n


class Asterisk:
    def __init__(self, cfg: dict, run_dir: Path):
        self.cfg, self.run = cfg, run_dir
        self.proc: asyncio.subprocess.Process | None = None
        self.ami_secret = ""

    async def start(self, register: bool, reg_expires: int = 300, timeout: float = 40.0, daemon: bool = False,
                    ring_s: int = 3) -> None:
        exe = shutil.which("asterisk") or "/usr/sbin/asterisk"
        self.exe = exe
        old = stop_old(exe, str(self.run / "etc" / "asterisk.conf"))
        if old:
            log.warning("stopped %d old Asterisk instance(s)", old)
        self.ami_secret = render.render(self.cfg, self.run, register, reg_expires, daemon=daemon, ring_s=ring_s)
        log_path = self.run / "var" / "log" / "console.log"
        self._log = open(log_path, "ab")
        self.proc = await asyncio.create_subprocess_exec(exe, "-f", "-C", str(self.run / "etc" / "asterisk.conf"),
                                                         stdin=asyncio.subprocess.DEVNULL, stdout=self._log,
                                                         stderr=asyncio.subprocess.STDOUT,
                                                         preexec_fn=_die_with_parent)
        # Wait for the full boot through the console socket, before anything logs in to AMI.
        conf = str(self.run / "etc" / "asterisk.conf")
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            if self.proc.returncode is not None:
                render.wipe_secrets()
                raise RuntimeError(f"asterisk exited with {self.proc.returncode}; see {log_path}")
            chk = await asyncio.create_subprocess_exec(exe, "-C", conf, "-rx", "core waitfullybooted",
                                                       stdout=asyncio.subprocess.PIPE,
                                                       stderr=asyncio.subprocess.STDOUT)
            try:
                out, _ = await asyncio.wait_for(chk.communicate(), 10)
            except asyncio.TimeoutError:
                chk.kill(); out = b""
            if b"fully booted" in out.lower():
                break
            if asyncio.get_running_loop().time() > deadline:
                await self.stop()
                raise RuntimeError(f"asterisk did not finish booting; see {log_path}")
            await asyncio.sleep(0.5)
        # Secret files stay in tmpfs while Asterisk runs (it may re-read them) and are wiped at stop.

    async def stop(self, timeout: float = 10.0) -> None:
        try:
            if self.proc and self.proc.returncode is None:
                self.proc.terminate()
                try:
                    await asyncio.wait_for(self.proc.wait(), timeout)
                except asyncio.TimeoutError:
                    self.proc.kill()
                    await self.proc.wait()
        finally:
            render.wipe_secrets()
            try:
                self._log.close()
            except Exception:
                pass

    async def cli(self, command: str, timeout: float = 10.0) -> str:
        """Run one Asterisk CLI command through the console socket."""
        p = await asyncio.create_subprocess_exec(self.exe, "-C", str(self.run / "etc" / "asterisk.conf"), "-rx", command,
                                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(p.communicate(), timeout)
        except asyncio.TimeoutError:
            p.kill()
            return ""
        return out.decode(errors="replace")
