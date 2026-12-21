"""Which gate key opens a voice session.

gemini-live-duplex-1 allows only a few sessions per key and day on the free tier (5, seen 2026-12-22). The server
refuses about 1.3 s AFTER interaction.create, so the gate cannot retry it. KeyBook remembers refused keys until their
reset time (kept on disk) and counts today's sessions, and open_live() pins the least used key that still has room.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import urllib.request
from pathlib import Path

from .client import LiveConfig, LiveSession

log = logging.getLogger("phone_agent.keys")
QUOTA = re.compile(r"rate limit|quota|RESOURCE_EXHAUSTED|\b429\b", re.I)


def is_quota(err) -> bool:
    return bool(QUOTA.search(str(err or "")))


def retry_seconds(msg: str, default: float = 3600.0) -> float:
    """'Please retry in 10h59m53s' -> 39593. No time in the text: one hour."""
    m = re.search(r"retry in\s+(?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", msg or "", re.I)
    if not m or not any(m.groups()):
        return default
    return int(m[1] or 0) * 3600 + int(m[2] or 0) * 60 + float(m[3] or 0)


class KeyBook:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.names: list[str] = []
        self.bad: dict[str, float] = {}       # key name -> unix time when it may be used again
        self.used: dict[str, list[float]] = {}  # key name -> start times of the last 24 h
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            self.bad, self.used, self.names = d.get("bad", {}), d.get("used", {}), d.get("names", [])
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        now = time.time()
        self.bad = {k: t for k, t in self.bad.items() if t > now}
        self.used = {k: [t for t in v if now - t < 86400] for k, v in self.used.items()}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"names": self.names, "bad": self.bad, "used": self.used}), encoding="utf-8")
        except OSError as e:
            log.warning("could not write %s: %s", self.path, e)

    def refresh(self, base_url: str, header: str, token: str) -> None:
        """Ask the gate for its key names (no secret in the answer). Not a gate, or no answer: keep the old list."""
        url = re.sub(r"^ws", "http", base_url.rstrip("/")) + "/__gate/status"
        try:
            req = urllib.request.Request(url, headers={header: token, "User-Agent": "phone-agent"})
            with urllib.request.urlopen(req, timeout=8) as r:
                names = [k["name"] for k in json.loads(r.read()).get("keys", [])]
        except Exception as e:
            log.info("key list not read: %s", e)
            return
        if names:
            self.names = names
            self._save()

    def free(self) -> list[str]:
        """Keys not refused right now, least used first."""
        now = time.time()
        return sorted((n for n in self.names if self.bad.get(n, 0) <= now),
                      key=lambda n: len([t for t in self.used.get(n, []) if now - t < 86400]))

    def started(self, name: str) -> None:
        if name:
            self.used.setdefault(name, []).append(time.time())
            self._save()

    def refused(self, name: str, msg: str) -> None:
        if name:
            self.bad[name] = time.time() + retry_seconds(msg)
            self._save()
            log.info("key %s refused for %.0f min; %d of %d keys left", name, (self.bad[name] - time.time()) / 60,
                     len(self.free()), len(self.names))


async def open_live(cfg: LiveConfig, book: KeyBook | None = None, timeout: float = 8.0) -> LiveSession:
    """Open a socket on a key with room left. Without a key list the gate picks the key itself."""
    pins = (book.free() if book else [])[:3] or [""]
    err: Exception | None = None
    for pin in pins:
        s = LiveSession(cfg)
        try:
            await asyncio.wait_for(s.open(pin=pin), timeout)
            return s
        except Exception as e:
            err = e
            await s.close()
    raise err if err else RuntimeError("no key")
