"""Number guard (spec 4.3). Checked before any SIP is sent."""
from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from . import config as C

log = logging.getLogger("phone_agent.guard")
log.addHandler(logging.NullHandler())
log.propagate = False

HOUR = 3600.0
DAY = 86400.0


@dataclass
class Decision:
    allowed: bool
    rule: str          # "ok" or the rule that refused
    number: str        # normalised form ("" if not parseable)
    detail: str = ""

    def __bool__(self) -> bool:
        return self.allowed


def normalise(raw: str) -> str:
    """Normalise to national form: +98912.., 0098912.., 912.. -> 0912..

    Other international numbers become 00<cc>... (refused later).
    Returns "" when the input holds anything but digits and separators.
    """
    s = (raw or "").strip()
    if not re.fullmatch(r"\+?[0-9\s\-().]+", s):
        return ""
    plus = s.startswith("+")
    digits = re.sub(r"\D", "", s)
    if not digits:
        return ""
    if plus:
        digits = "00" + digits
    if digits.startswith("0098"):
        return "0" + digits[4:]
    if digits.startswith("00"):
        return digits
    if digits.startswith("0"):
        return digits
    return "0" + digits


def _log_refusal(number: str, rule: str, detail: str, cfg: Mapping | None) -> None:
    msg = f"REFUSED rule={rule} number={number or '?'} {detail}".strip()
    log.warning(msg)
    if cfg is not None:
        try:
            d = C.data_dir(cfg) / "logs"
            d.mkdir(parents=True, exist_ok=True)
            with open(d / "guard.log", "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
        except OSError:
            pass


class Counters:
    """Timestamps of calls and sessions in a small JSON file (no numbers stored)."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def _load(self) -> dict:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
            return {"calls": [float(x) for x in d.get("calls", [])],
                    "sessions": [float(x) for x in d.get("sessions", [])]}
        except (OSError, ValueError):
            return {"calls": [], "sessions": []}

    def _save(self, d: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.replace(tmp, self.path)

    def counts(self, now: float) -> dict:
        d = self._load()
        calls = [t for t in d["calls"] if now - t < DAY]
        sess = [t for t in d["sessions"] if now - t < DAY]
        return {"hour": sum(1 for t in calls if now - t < HOUR),
                "day": len(calls), "sessions_day": len(sess)}

    def add(self, kind: str, now: float) -> None:
        d = self._load()
        d[kind].append(now)
        d["calls"] = [t for t in d["calls"] if now - t < DAY]
        d["sessions"] = [t for t in d["sessions"] if now - t < DAY]
        self._save(d)


def counters_for(cfg: Mapping) -> Counters:
    return Counters(C.data_dir(cfg) / "guard.json")


def check(number: str, cfg: Mapping | None = None, now: float | None = None,
          counters: Counters | None = None, need_session: bool = True) -> Decision:
    """Decide whether a call to `number` may start. Does not record anything."""
    cfg = cfg if cfg is not None else C.load()
    now = time.time() if now is None else now
    n = normalise(number)

    def refuse(rule: str, detail: str = "") -> Decision:
        _log_refusal(n, rule, detail, cfg)
        return Decision(False, rule, n, detail)

    if not n:
        return refuse("invalid")
    if n.startswith("00"):
        return refuse("international", "numbers starting 00 are refused")
    if len(n) < 8 or len(re.sub(r"\D", "", number)) < 8:
        return refuse("too_short", "fewer than 8 digits")
    for p in C.get(cfg, "guard.premium_prefixes", []):
        p = re.sub(r"\D", "", str(p))
        if p and (n.startswith(p) or n.startswith("0" + p.lstrip("0"))):
            return refuse("premium", f"prefix {p}")
    allowed = {normalise(a) for a in C.get(cfg, "guard.allowed_numbers", [])}
    allowed.discard("")
    if n not in allowed and not C.get(cfg, "guard.allow_any_national", False):
        return refuse("not_allowed", "not in guard.allowed_numbers")

    ctr = counters or counters_for(cfg)
    c = ctr.counts(now)
    if c["hour"] >= int(C.get(cfg, "guard.max_calls_per_hour", 6)):
        return refuse("hourly_cap", f"{c['hour']} calls in the last hour")
    if c["day"] >= int(C.get(cfg, "guard.max_calls_per_day", 20)):
        return refuse("daily_cap", f"{c['day']} calls in the last 24 h")
    if need_session and c["sessions_day"] >= int(C.get(cfg, "guard.max_sessions_per_day", 5)):
        return refuse("session_budget", f"{c['sessions_day']} sessions in the last 24 h")
    return Decision(True, "ok", n)


def record_call(cfg: Mapping, now: float | None = None, counters: Counters | None = None) -> None:
    (counters or counters_for(cfg)).add("calls", time.time() if now is None else now)


def record_session(cfg: Mapping, now: float | None = None, counters: Counters | None = None) -> None:
    (counters or counters_for(cfg)).add("sessions", time.time() if now is None else now)
