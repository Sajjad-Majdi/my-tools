"""Probe steps (spec 2.3). stdlib only, UDP.

Hard rules kept here:
- source UDP port is never 5060 (default 5070)
- Via has rport and a z9hG4bK branch; retransmit 0.5/1/2 s, give up at 8 s
- never `Contact: *`; challenge and fetch carry no Contact
- lockout guard: at most 2 authenticated requests ending in 401/403 per 24 h
- every message is logged with response= masked; no password anywhere
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import socket
import struct
import time
from pathlib import Path
from typing import Callable, Mapping

from .. import config as C
from . import sipmsg as S

MAX_AUTH_FAILURES = 2
WINDOW = 24 * 3600.0
STEPS = ("ghost", "secret", "dns", "options", "challenge", "fetch", "register", "unregister")


class ProbeError(Exception):
    pass


class LockoutRefused(ProbeError):
    pass


class NoAnswer(ProbeError):
    pass


# ---------------------------------------------------------------- state

class State:
    """data/probe/state.json: lockout budget, username form, saved register info."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self.path = Path(path)
        self.clock = clock

    def _load(self) -> dict:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = {}
        d.setdefault("auth", [])      # [{"t": float, "state": "pending"|"failed"}]
        d.setdefault("forms", [])     # [{"h": str, "t": float}]
        d.setdefault("register", None)
        return d

    def _save(self, d: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=1)
        os.replace(tmp, self.path)

    def _recent(self, d: dict) -> list[dict]:
        now = self.clock()
        return [a for a in d["auth"] if now - a["t"] < WINDOW]

    def used(self) -> int:
        return len(self._recent(self._load()))

    def ensure_budget(self) -> None:
        if self.used() >= MAX_AUTH_FAILURES:
            raise LockoutRefused(
                f"lockout guard: {self.used()} authenticated requests ended in 401/403 or "
                f"are unresolved in the last 24 h (max {MAX_AUTH_FAILURES}). Nothing sent.")

    def reserve(self) -> float:
        """Count an authenticated request before sending; released on a good outcome."""
        self.ensure_budget()
        d = self._load()
        t = self.clock()
        d["auth"] = self._recent(d) + [{"t": t, "state": "pending"}]
        self._save(d)
        return t

    def release(self, token: float) -> None:
        d = self._load()
        d["auth"] = [a for a in d["auth"] if a["t"] != token]
        self._save(d)

    def fail(self, token: float) -> None:
        d = self._load()
        for a in d["auth"]:
            if a["t"] == token:
                a["state"] = "failed"
        self._save(d)

    def check_form(self, h: str) -> None:
        d = self._load()
        now = self.clock()
        for f in d["forms"]:
            if now - f["t"] < WINDOW and f["h"] != h:
                raise LockoutRefused(
                    "username form guard: another digest username was used in the last 24 h. "
                    "Only one form per day. Nothing sent.")

    def note_form(self, h: str) -> None:
        d = self._load()
        now = self.clock()
        d["forms"] = [f for f in d["forms"] if now - f["t"] < WINDOW]
        if not any(f["h"] == h for f in d["forms"]):
            d["forms"].append({"h": h, "t": now})
        self._save(d)

    def get_register(self) -> dict | None:
        return self._load()["register"]

    def set_register(self, reg: dict | None) -> None:
        d = self._load()
        d["register"] = reg
        self._save(d)


def form_hash(username: str) -> str:
    return hashlib.sha256(username.encode()).hexdigest()[:12]


# ---------------------------------------------------------------- log

class ProbeLog:
    def __init__(self, directory: Path, cfg: Mapping | None, env: Mapping[str, str] | None):
        self.dir = Path(directory)
        self.cfg = cfg
        self.env = env
        self.path: Path | None = None

    def write(self, text: str) -> None:
        if self.path is None:
            self.dir.mkdir(parents=True, exist_ok=True)
            self.path = self.dir / (time.strftime("%Y%m%d-%H%M%S") + ".log")
        line = C.redact(text, self.cfg, env=self.env)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(time.strftime("[%H:%M:%S] ") + line.rstrip("\n") + "\n")

    def message(self, direction: str, addr, raw: bytes) -> None:
        text = raw.decode("utf-8", "replace").replace("\r\n", "\n")
        self.write(f"{direction} {addr[0]}:{addr[1]}\n{text}")


# ---------------------------------------------------------------- transport

class Transport:
    def __init__(self, probe: "Probe", timeout: float = 8.0, t1: float = 0.5):
        self.p = probe
        self.timeout = timeout
        self.t1 = t1
        self.sock: socket.socket | None = None
        self.dest: tuple[str, int] | None = None
        self.local_ip = ""
        self.local_port = 0

    def open(self) -> None:
        if self.sock:
            return
        sip = self.p.cfg["sip"]
        port = int(sip["local_port"])
        if port == 5060:
            raise ProbeError("source port 5060 is not allowed (use 5070)")
        host, dport = sip["host"], int(sip["port"])
        self.dest = socket.getaddrinfo(host, dport, socket.AF_INET, socket.SOCK_DGRAM)[0][4]
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind((sip.get("bind_ip") or "0.0.0.0", port))
        self.sock = s
        self.local_port = s.getsockname()[1]
        if self.local_port == 5060:
            raise ProbeError("source port 5060 is not allowed")
        self.local_ip = self.p.local_ip_override or sip.get("local_ip") or self._route_ip()

    def _route_ip(self) -> str:
        t = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            t.connect(self.dest)  # no packet is sent by connect() on UDP
            return t.getsockname()[0]
        finally:
            t.close()

    def close(self) -> None:
        if self.sock:
            self.sock.close()
            self.sock = None

    def _send(self, data: bytes, addr=None) -> None:
        addr = addr or self.dest
        self.p.log.message("SEND", addr, data)
        self.sock.sendto(data, addr)

    def transact(self, data: bytes, call_id: str, cseq: int, method: str) -> S.Message:
        """Send and wait for the final response; resend at t1, 2*t1, 4*t1 (0.5/1/2 s)."""
        self.open()
        clock = time.monotonic
        start = clock()
        deadline = start + self.timeout
        resends = 0
        interval = self.t1
        next_resend = start + interval
        self._send(data)
        while True:
            now = clock()
            if now >= deadline:
                raise NoAnswer(f"no answer in {self.timeout:g} s")
            wake = next_resend if resends < 3 else deadline
            self.sock.settimeout(max(0.005, min(wake, deadline) - now))
            try:
                raw, addr = self.sock.recvfrom(65535)
            except socket.timeout:
                if resends < 3 and clock() >= next_resend and clock() < deadline:
                    self.p.log.write(f"retransmit {resends + 1}")
                    self._send(data)
                    resends += 1
                    interval *= 2
                    next_resend = clock() + interval
                continue
            except ConnectionResetError:
                continue
            self.p.log.message("RECV", addr, raw)
            try:
                msg = S.parse(raw)
            except ValueError:
                continue
            if msg.is_request:
                self.handle_incoming(msg, addr)
                continue
            if msg.call_id != call_id or msg.cseq != (cseq, method):
                continue
            if 100 <= msg.status < 200:
                continue
            return msg

    def handle_incoming(self, msg: S.Message, addr) -> None:
        if msg.method == "INVITE":
            self.p.out(f"incoming INVITE from={msg.get('from')} to={msg.get('to')} "
                       f"src={addr[0]}:{addr[1]} -> answering 486 Busy Here")
            self._send(S.build_response(msg, 486, "Busy Here", to_tag=S.new_tag()), addr)
        elif msg.method == "OPTIONS":
            self._send(S.build_response(msg, 200, "OK"), addr)
        elif msg.method != "ACK":
            self.p.log.write(f"ignored incoming {msg.method}")

    def listen(self, seconds: float) -> None:
        self.open()
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.sock.settimeout(max(0.01, min(0.5, end - time.monotonic())))
            try:
                raw, addr = self.sock.recvfrom(65535)
            except (socket.timeout, ConnectionResetError):
                continue
            self.p.log.message("RECV", addr, raw)
            try:
                msg = S.parse(raw)
            except ValueError:
                continue
            if msg.is_request:
                self.handle_incoming(msg, addr)


# ---------------------------------------------------------------- DNS

def system_resolvers() -> list[str]:
    out: list[str] = []
    if os.name == "nt":
        try:
            import winreg
            base = r"SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as k:
                for i in range(winreg.QueryInfoKey(k)[0]):
                    with winreg.OpenKey(k, winreg.EnumKey(k, i)) as ik:
                        for name in ("NameServer", "DhcpNameServer"):
                            try:
                                v, _ = winreg.QueryValueEx(ik, name)
                            except OSError:
                                continue
                            out += [x for x in v.replace(",", " ").split() if ":" not in x]
        except OSError:
            pass
    else:
        try:
            for ln in open("/etc/resolv.conf"):
                p = ln.split()
                if len(p) == 2 and p[0] == "nameserver" and ":" not in p[1]:
                    out.append(p[1])
        except OSError:
            pass
    seen, res = set(), []
    for x in out:
        if x not in seen:
            seen.add(x)
            res.append(x)
    return res


QTYPES = {"A": 1, "NAPTR": 35, "SRV": 33}


def dns_build_query(name: str, qtype: int, qid: int | None = None) -> bytes:
    qid = random.randrange(65536) if qid is None else qid
    q = b"".join(bytes([len(l)]) + l.encode("ascii") for l in name.rstrip(".").split(".")) + b"\0"
    return struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0) + q + struct.pack(">HH", qtype, 1)


def _dns_name(data: bytes, pos: int) -> tuple[str, int]:
    labels, end, jumped, hops = [], None, False, 0
    while True:
        n = data[pos]
        if n == 0:
            pos += 1
            break
        if n & 0xC0 == 0xC0:
            ptr = ((n & 0x3F) << 8) | data[pos + 1]
            if not jumped:
                end = pos + 2
            jumped = True
            pos = ptr
            hops += 1
            if hops > 20:
                raise ValueError("dns name loop")
            continue
        labels.append(data[pos + 1:pos + 1 + n].decode("ascii", "replace"))
        pos += 1 + n
    return ".".join(labels), (end if jumped else pos)


def dns_parse_response(data: bytes) -> tuple[int, list[dict]]:
    """Return (rcode, records). Record: {type, name, ttl, ...fields}."""
    qid, flags, qd, an, _, _ = struct.unpack(">HHHHHH", data[:12])
    rcode = flags & 0xF
    pos = 12
    for _ in range(qd):
        _, pos = _dns_name(data, pos)
        pos += 4
    recs = []
    for _ in range(an):
        name, pos = _dns_name(data, pos)
        rtype, _cls, ttl, rdlen = struct.unpack(">HHIH", data[pos:pos + 10])
        pos += 10
        rd = data[pos:pos + rdlen]
        r: dict = {"type": rtype, "name": name, "ttl": ttl}
        if rtype == 1 and rdlen == 4:
            r["address"] = socket.inet_ntoa(rd)
        elif rtype == 33:
            pr, w, port = struct.unpack(">HHH", rd[:6])
            tgt, _ = _dns_name(data, pos + 6)
            r.update(priority=pr, weight=w, port=port, target=tgt)
        elif rtype == 35:
            order, pref = struct.unpack(">HH", rd[:4])
            p = 4
            parts = []
            for _i in range(3):
                n = rd[p]
                parts.append(rd[p + 1:p + 1 + n].decode("ascii", "replace"))
                p += 1 + n
            repl, _ = _dns_name(data, pos + p)
            r.update(order=order, preference=pref, flags=parts[0], service=parts[1],
                     regexp=parts[2], replacement=repl)
        recs.append(r)
        pos += rdlen
    return rcode, recs


def dns_query(name: str, qtype: str, server: str, port: int = 53, timeout: float = 3.0) -> tuple[int, list[dict]]:
    qid = random.randrange(65536)
    pkt = dns_build_query(name, QTYPES[qtype], qid)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        s.sendto(pkt, (server, port))
        while True:
            data, _ = s.recvfrom(4096)
            if len(data) >= 2 and struct.unpack(">H", data[:2])[0] == qid:
                return dns_parse_response(data)
    finally:
        s.close()


# ---------------------------------------------------------------- probe

class RegCtx:
    def __init__(self, call_id: str, from_tag: str, cseq: int = 0):
        self.call_id, self.from_tag, self.cseq = call_id, from_tag, cseq

    def next(self) -> int:
        self.cseq += 1
        return self.cseq


class Probe:
    def __init__(self, cfg: Mapping, env: Mapping[str, str] | None = None,
                 out: Callable[[str], None] | None = None, timeout: float = 8.0,
                 t1: float = 0.5, resolvers: list[str] | None = None, dns_port: int = 53):
        self.cfg = cfg
        self.env = env if env is not None else os.environ
        self._out = out or print
        ddir = C.data_dir(cfg) / "probe"
        self.state = State(ddir / "state.json")
        self.log = ProbeLog(ddir, cfg, self.env)
        self.tx = Transport(self, timeout=timeout, t1=t1)
        self.local_ip_override: str | None = None
        self.resolvers = resolvers
        self.dns_port = dns_port
        self.auth_user_arg: str | None = None

    # -- output (always redacted)
    def out(self, text: str) -> None:
        text = C.redact(text, self.cfg, env=self.env)
        self.log.write("OUT " + text)
        self._out(text)

    # -- identities
    def _sip_user(self) -> str:
        v = C.env_value(self.cfg, "sip.user_env", self.env)
        if not v:
            raise ProbeError(f"env var {C.get(self.cfg, 'sip.user_env')} is not set")
        return v

    def _password(self) -> str:
        v = C.env_value(self.cfg, "sip.password_env", self.env)
        if not v:
            raise ProbeError(f"env var {C.get(self.cfg, 'sip.password_env')} is not set")
        return v

    def _auth_user(self) -> str:
        return self.auth_user_arg or C.get(self.cfg, "sip.auth_user") or self._sip_user()

    def _domain(self) -> str:
        return C.get(self.cfg, "sip.domain") or C.get(self.cfg, "sip.host")

    # -- message building
    def _headers(self, method: str, from_uri: str, to_uri: str, call_id: str, cseq: int,
                 from_tag: str, extra: list[tuple[str, str]] | None = None) -> list[tuple[str, str]]:
        t = self.tx
        h = [
            ("Via", f"SIP/2.0/UDP {t.local_ip}:{t.local_port};rport;branch={S.new_branch()}"),
            ("Max-Forwards", "70"),
            ("From", f"<{from_uri}>;tag={from_tag}"),
            ("To", f"<{to_uri}>"),
            ("Call-ID", call_id),
            ("CSeq", f"{cseq} {method}"),
            ("User-Agent", C.get(self.cfg, "sip.user_agent", "phone-agent")),
        ]
        return h + list(extra or [])

    def _register_bytes(self, ctx: RegCtx, cseq: int, contact_expires: int | None = None,
                        auth: tuple[str, str] | None = None, contact_user: str | None = None) -> bytes:
        user, dom = self._sip_user(), self._domain()
        extra: list[tuple[str, str]] = []
        if contact_expires is not None:
            t = self.tx
            cu = contact_user or user
            extra.append(("Contact", f"<sip:{cu}@{t.local_ip}:{t.local_port}>;expires={contact_expires}"))
        if auth:
            extra.append(auth)
        h = self._headers("REGISTER", f"sip:{user}@{dom}", f"sip:{user}@{dom}",
                          ctx.call_id, cseq, ctx.from_tag, extra)
        return S.build_request("REGISTER", f"sip:{dom}", h)

    def _register_plain(self, ctx: RegCtx, contact_expires: int | None,
                        contact_user: str | None = None) -> S.Message:
        cseq = ctx.next()
        return self.tx.transact(self._register_bytes(ctx, cseq, contact_expires, contact_user=contact_user),
                                ctx.call_id, cseq, "REGISTER")

    def _register_authed(self, ctx: RegCtx, challenge_resp: S.Message,
                         contact_expires: int | None, contact_user: str | None = None) -> S.Message:
        """Authenticated REGISTER with the lockout guard around it."""
        ch = S.pick_challenge(S.parse_challenges(challenge_resp))
        user, pw = self._auth_user(), self._password()
        h = form_hash(user)
        self.state.check_form(h)
        uri = f"sip:{self._domain()}"
        for attempt in range(2):
            token = self.state.reserve()
            self.state.note_form(h)
            cseq = ctx.next()
            auth = (ch.auth_header, S.build_authorization(ch, user, pw, "REGISTER", uri))
            data = self._register_bytes(ctx, cseq, contact_expires, auth, contact_user=contact_user)
            resp = self.tx.transact(data, ctx.call_id, cseq, "REGISTER")
            if resp.status in (401, 403, 407):
                chs = S.parse_challenges(resp)
                if attempt == 0 and resp.status != 403 and any(c.stale for c in chs):
                    self.state.release(token)   # stale nonce: password may be right
                    ch = S.pick_challenge(chs)
                    self.out("stale nonce, retrying once")
                    continue
                self.state.fail(token)
                return resp
            self.state.release(token)
            return resp
        raise ProbeError("unreachable")

    def _precheck_auth(self) -> None:
        """Refuse before any packet when an authenticated request is not allowed."""
        self.state.ensure_budget()
        self._password()
        self.state.check_form(form_hash(self._auth_user()))

    # -- reporting helpers
    def _describe(self, resp: S.Message) -> None:
        self.out(f"status: {resp.status} {resp.reason}")
        for h in ("Server", "User-Agent", "Allow", "Supported", "Warning"):
            v = resp.get(h)
            if v:
                self.out(f"{h}: {v}")
        vi = S.via_info(resp)
        if vi.get("received") or vi.get("rport"):
            self.out(f"seen as: {vi.get('received', '?')}:{vi.get('rport', '?')}")

    def _describe_challenge(self, resp: S.Message) -> S.Challenge | None:
        chs = S.parse_challenges(resp)
        for c in chs:
            self.out(f"challenge: realm={c.realm} algorithm={c.algorithm} "
                     f"qop={','.join(c.qop) or '-'} stale={c.stale} opaque={'yes' if c.opaque else 'no'}")
        try:
            return S.pick_challenge(chs)
        except S.UnsupportedChallenge as e:
            self.out(f"STOP: {e}. Go to spec 5.2.")
            return None
        except ValueError:
            return None

    def _describe_contacts(self, resp: S.Message) -> list[dict]:
        cs = [S.contact_info(v) for v in resp.values("contact")]
        self.out(f"bindings: {len(cs)}")
        for c in cs:
            self.out(f"  contact {c['raw']}")
        for h in ("P-Associated-URI", "Service-Route", "Path"):
            for v in resp.values(h):
                self.out(f"{h}: {v}")
        return cs

    # -- steps
    def step_secret(self) -> dict:
        name = C.get(self.cfg, "sip.password_env")
        pw = C.env_value(self.cfg, "sip.password_env", self.env)
        info: dict = {"env": name, "set": pw is not None}
        if pw is not None:
            info.update(
                length=len(pw),
                has_lower=any(c.islower() for c in pw),
                has_upper=any(c.isupper() for c in pw),
                has_digit=any(c.isdigit() for c in pw),
                has_symbol=any(not c.isalnum() and not c.isspace() for c in pw),
                has_space=any(c.isspace() for c in pw),
                has_non_ascii=any(ord(c) > 127 for c in pw),
                all_same_char=len(set(pw)) == 1,
                looks_masked=all(c in "*\u2022\u25cf xX" for c in pw.replace(" ", "")) and bool(pw.strip()),
            )
        user = C.env_value(self.cfg, "sip.user_env", self.env)
        info["user_env_set"] = user is not None
        self.out("password-check " + json.dumps(info))
        return info

    def step_dns(self) -> dict:
        host, dom = C.get(self.cfg, "sip.host"), self._domain()
        res: dict = {"a": [], "srv": [], "naptr": []}
        try:
            infos = socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_DGRAM)
            res["a"] = sorted({i[4][0] for i in infos})
        except OSError as e:
            self.out(f"A {host}: no answer ({e})")
        if res["a"]:
            self.out(f"A {host}: {', '.join(res['a'])}")
        servers = self.resolvers if self.resolvers is not None else system_resolvers()
        if not servers:
            self.out("SRV/NAPTR: no system resolver found, skipped")
        for qtype, key, qname in (("SRV", "srv", f"_sip._udp.{dom}"), ("NAPTR", "naptr", dom)):
            if not servers:
                break
            for srv in servers:
                try:
                    rcode, recs = dns_query(qname, qtype, srv, self.dns_port)
                except (OSError, ValueError, struct.error):
                    continue
                res[key] = recs
                if recs:
                    for r in recs:
                        if qtype == "SRV":
                            self.out(f"SRV {qname}: {r['target']}:{r['port']} prio={r['priority']} weight={r['weight']}")
                        else:
                            self.out(f"NAPTR {qname}: {r['service']} {r['replacement']} order={r['order']}")
                else:
                    self.out(f"{qtype} {qname}: none (rcode {rcode})")
                break
            else:
                self.out(f"{qtype} {qname}: resolvers did not answer")
        if not res["a"]:
            self.out("STOP: no A record")
        return res

    def step_options(self) -> dict:
        dom = self._domain()
        call_id, tag = S.new_call_id(), S.new_tag()
        self.tx.open()
        data = S.build_request("OPTIONS", f"sip:{dom}", self._headers(
            "OPTIONS", f"sip:ping@{dom}", f"sip:{dom}", call_id, 1, tag, [("Accept", "application/sdp")]))
        try:
            resp = self.tx.transact(data, call_id, 1, "OPTIONS")
        except NoAnswer as e:
            self.out(f"OPTIONS: {e}. Go to spec 2.6.")
            raise
        self._describe(resp)
        return {"status": resp.status}

    def _new_ctx(self) -> RegCtx:
        return RegCtx(S.new_call_id(self._domain()), S.new_tag())

    def step_challenge(self) -> dict:
        self.tx.open()
        ctx = self._new_ctx()
        resp = self._register_plain(ctx, None)   # no Contact on purpose
        self._describe(resp)
        if resp.status == 200:
            self.out("200 without challenge: the core trusts our IP")
            return {"status": 200}
        ch = self._describe_challenge(resp)
        return {"status": resp.status, "algorithm": ch.algorithm if ch else None}

    def step_fetch(self) -> dict:
        self._precheck_auth()
        self.tx.open()
        ctx = self._new_ctx()
        resp = self._register_plain(ctx, None)   # no Contact
        if resp.status == 200:
            self.out("200 without challenge: the core trusts our IP")
            self._describe_contacts(resp)
            return {"status": 200}
        if resp.status not in (401, 407):
            self._describe(resp)
            return {"status": resp.status}
        if self._describe_challenge(resp) is None:
            return {"status": resp.status, "stopped": True}
        resp = self._register_authed(ctx, resp, None)  # still no Contact
        self._describe(resp)
        if resp.status == 200:
            self.out("200: password is right")
            cs = self._describe_contacts(resp)
            return {"status": 200, "bindings": len(cs)}
        if resp.status in (401, 403):
            self.out(f"{resp.status}: counted ({self.state.used()}/{MAX_AUTH_FAILURES} in 24 h). Stop.")
        elif resp.status in (400, 501):
            self.out("Contact may be required: go to P4 (register) with the same caution")
        return {"status": resp.status}

    def step_register(self, expires: int = 60, listen: float | None = None) -> dict:
        self._precheck_auth()
        self.tx.open()
        ctx = self._new_ctx()
        resp = self._register_plain(ctx, None)   # fetch the challenge without creating a binding
        if resp.status in (401, 407):
            if self._describe_challenge(resp) is None:
                return {"status": resp.status, "stopped": True}
            resp = self._register_authed(ctx, resp, expires)
        elif resp.status == 200:
            self.out("no challenge: sending the binding without credentials")
            resp = self._register_plain(ctx, expires)
            if resp.status in (401, 407):   # the binding itself is challenged: answer with the digest
                if self._describe_challenge(resp) is None:
                    return {"status": resp.status, "stopped": True}
                resp = self._register_authed(ctx, resp, expires)
        self._describe(resp)
        result: dict = {"status": resp.status}
        if resp.status == 423:
            me = resp.get("min-expires")
            self.out(f"423 Min-Expires: {me}")
            if me and me.strip().isdigit() and int(me) > 300:
                self.out("STOP: Min-Expires > 300, report")
            return result
        if resp.status != 200:
            if resp.status in (401, 403):
                self.out(f"{resp.status}: counted ({self.state.used()}/{MAX_AUTH_FAILURES} in 24 h). Stop.")
            return result
        cs = self._describe_contacts(resp)
        vi = S.via_info(resp)
        mine = {(self.tx.local_ip, self.tx.local_port)}
        if vi.get("received"):
            try:
                mine.add((vi["received"], int(vi.get("rport") or self.tx.local_port)))
            except ValueError:
                pass
        ours = [c for c in cs if (c["host"], c["port"]) in mine]
        others = [c for c in cs if c not in ours]
        verdict = "unknown"
        if ours:
            verdict = "multi" if others else "replace"
        self.out(f"verdict: {verdict} (ours={len(ours)} others={len(others)})")
        result.update(verdict=verdict, ours=len(ours), others=len(others))
        self.state.set_register({
            "call_id": ctx.call_id, "from_tag": ctx.from_tag, "cseq": ctx.cseq,
            "local_ip": self.tx.local_ip, "local_port": self.tx.local_port,
            "expires": expires, "saved_at": time.time()})
        wait = min(float(expires), 120.0) if listen is None else listen
        if wait > 0:
            self.out(f"listening {wait:g} s for incoming calls (INVITE is answered 486)")
            self.tx.listen(wait)
        return result

    def step_unregister(self) -> dict:
        reg = self.state.get_register()
        if not reg:
            raise ProbeError("no saved registration: run `probe register` first")
        self._precheck_auth()
        self.local_ip_override = reg.get("local_ip")
        self.tx.open()
        ctx = RegCtx(reg["call_id"], reg["from_tag"], int(reg["cseq"]))
        resp = self._register_plain(ctx, 0)
        if resp.status in (401, 407):
            if self._describe_challenge(resp) is None:
                return {"status": resp.status, "stopped": True}
            resp = self._register_authed(ctx, resp, 0)
        self._describe(resp)
        if resp.status == 200:
            self.out("200: our binding is removed")
            self.state.set_register(None)
            self._describe_contacts(resp)
        else:
            reg["cseq"] = ctx.cseq
            self.state.set_register(reg)
        return {"status": resp.status}

    def close(self) -> None:
        self.tx.close()

    def step_ghost(self) -> None:
        """P3b: remove a contact that does not exist (expires=0). Creates no binding.
        401 -> prove the password with a digest; 200 -> the password cannot be proven this way."""
        self._precheck_auth()
        self.tx.open()
        ctx = self._new_ctx()
        resp = self._register_plain(ctx, 0, contact_user="pa-probe")
        self._describe(resp)
        if resp.status in (401, 407):
            self.out("challenge received; sending the digest (still no binding)")
            resp2 = self._register_authed(ctx, resp, 0, contact_user="pa-probe")
            self._describe(resp2)
            if resp2.status == 200:
                self.out("PASSWORD OK")
            elif resp2.status in (401, 403, 407):
                self.out("PASSWORD REJECTED (counted by the lockout guard)")
        elif resp.status == 200:
            self.out("200 without challenge: the password cannot be proven by this step")


def run(step: str, cfg: Mapping, *, expires: int = 60, auth_user: str | None = None,
        listen: float | None = None, env: Mapping[str, str] | None = None,
        out: Callable[[str], None] | None = None, timeout: float = 8.0, t1: float = 0.5) -> int:
    """Run one probe step. Exit code: 0 ok, 1 refused/error, 2 no answer."""
    if step not in STEPS:
        raise ValueError(f"unknown step {step}")
    p = Probe(cfg, env=env, out=out, timeout=timeout, t1=t1)
    p.auth_user_arg = auth_user
    try:
        if step == "register":
            p.step_register(expires, listen)
        elif step == "secret":
            p.step_secret()
        else:
            getattr(p, "step_" + step)()
        return 0
    except NoAnswer as e:
        p.out(f"NO ANSWER: {e}")
        return 2
    except (ProbeError, S.UnsupportedChallenge, ValueError, OSError) as e:
        p.out(f"ERROR: {e}")
        return 1
    finally:
        p.close()
