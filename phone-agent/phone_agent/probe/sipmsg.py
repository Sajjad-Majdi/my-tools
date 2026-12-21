"""SIP message build/parse and digest auth (MD5, qop=auth). stdlib only."""
from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass, field

CRLF = "\r\n"

COMPACT = {
    "v": "via", "f": "from", "t": "to", "i": "call-id", "m": "contact",
    "c": "content-type", "l": "content-length", "k": "supported",
    "s": "subject", "e": "content-encoding", "o": "event",
    "u": "allow-events", "r": "refer-to", "b": "referred-by", "x": "session-expires",
}


def canon(name: str) -> str:
    n = name.strip().lower()
    return COMPACT.get(n, n)


def split_values(value: str) -> list[str]:
    """Split a comma separated header value, ignoring commas in quotes and <>."""
    out, cur, q, ang = [], [], False, 0
    for ch in value:
        if ch == '"':
            q = not q
        elif not q and ch == "<":
            ang += 1
        elif not q and ch == ">" and ang:
            ang -= 1
        if ch == "," and not q and not ang:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    last = "".join(cur).strip()
    if last or out:
        out.append(last)
    return [v for v in out if v]


def new_branch() -> str:
    return "z9hG4bK" + secrets.token_hex(8)


def new_tag() -> str:
    return secrets.token_hex(6)


def new_call_id(host: str = "phone-agent") -> str:
    return f"{secrets.token_hex(10)}@{host}"


class Message:
    def __init__(self, start_line: str, headers: list[tuple[str, str]] | None = None,
                 body: bytes = b""):
        self.start_line = start_line
        self.headers: list[tuple[str, str]] = list(headers or [])
        self.body = body

    # --- start line ---
    @property
    def is_request(self) -> bool:
        return not self.start_line.startswith("SIP/2.0")

    @property
    def method(self) -> str:
        return self.start_line.split(" ", 1)[0] if self.is_request else self.cseq[1]

    @property
    def uri(self) -> str:
        return self.start_line.split(" ")[1] if self.is_request else ""

    @property
    def status(self) -> int:
        if self.is_request:
            return 0
        try:
            return int(self.start_line.split(" ")[1])
        except (IndexError, ValueError):
            return 0

    @property
    def reason(self) -> str:
        parts = self.start_line.split(" ", 2)
        return parts[2] if not self.is_request and len(parts) > 2 else ""

    # --- headers ---
    def get_all(self, name: str) -> list[str]:
        c = canon(name)
        return [v for k, v in self.headers if canon(k) == c]

    def get(self, name: str, default: str | None = None) -> str | None:
        vals = self.get_all(name)
        return vals[0] if vals else default

    def values(self, name: str) -> list[str]:
        """All comma separated values over all header lines of that name."""
        out: list[str] = []
        for v in self.get_all(name):
            out.extend(split_values(v))
        return out

    def add(self, name: str, value: str) -> None:
        self.headers.append((name, value))

    @property
    def cseq(self) -> tuple[int, str]:
        v = (self.get("cseq") or "0 ").split()
        try:
            return int(v[0]), (v[1] if len(v) > 1 else "")
        except ValueError:
            return 0, ""

    @property
    def call_id(self) -> str:
        return (self.get("call-id") or "").strip()

    def check_contact(self) -> None:
        for v in self.get_all("contact"):
            if v.strip().startswith("*"):
                raise ValueError("Contact: * is never allowed")

    def to_bytes(self) -> bytes:
        self.check_contact()
        hdrs = [(k, v) for k, v in self.headers if canon(k) != "content-length"]
        hdrs.append(("Content-Length", str(len(self.body))))
        text = self.start_line + CRLF + "".join(f"{k}: {v}{CRLF}" for k, v in hdrs) + CRLF
        return text.encode("utf-8") + self.body

    def __str__(self) -> str:
        return self.to_bytes().decode("utf-8", "replace")


def parse(data: bytes | str) -> Message:
    if isinstance(data, str):
        data = data.encode("utf-8")
    m = re.search(rb"\r?\n\r?\n", data)
    head, body = (data[:m.start()], data[m.end():]) if m else (data, b"")
    lines = head.decode("utf-8", "replace").replace("\r\n", "\n").split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines:
        raise ValueError("empty SIP message")
    start = lines[0].strip()
    if not (start.startswith("SIP/2.0") or re.match(r"^[A-Z]+ \S+ SIP/2\.0$", start)):
        raise ValueError(f"bad start line: {start[:40]!r}")
    hdrs: list[tuple[str, str]] = []
    for ln in lines[1:]:
        if ln[:1] in (" ", "\t") and hdrs:
            k, v = hdrs[-1]
            hdrs[-1] = (k, v + " " + ln.strip())
            continue
        if ":" not in ln:
            continue
        k, v = ln.split(":", 1)
        hdrs.append((k.strip(), v.strip()))
    msg = Message(start, hdrs, body)
    cl = msg.get("content-length")
    if cl and cl.strip().isdigit():
        msg.body = body[: int(cl)]
    return msg


def build_request(method: str, uri: str, headers: list[tuple[str, str]],
                  body: bytes = b"") -> bytes:
    msg = Message(f"{method} {uri} SIP/2.0", headers, body)
    return msg.to_bytes()


def build_response(req: Message, status: int, reason: str,
                   extra: list[tuple[str, str]] | None = None, to_tag: str | None = None) -> bytes:
    hdrs: list[tuple[str, str]] = [("Via", v) for v in req.get_all("via")]
    hdrs.append(("From", req.get("from") or ""))
    to = req.get("to") or ""
    if to_tag and "tag=" not in to:
        to += f";tag={to_tag}"
    hdrs.append(("To", to))
    hdrs.append(("Call-ID", req.call_id))
    hdrs.append(("CSeq", req.get("cseq") or ""))
    hdrs.extend(extra or [])
    return Message(f"SIP/2.0 {status} {reason}", hdrs).to_bytes()


# --- header helpers ---

def header_params(value: str) -> dict[str, str]:
    """Parameters after the first ';' outside <> and quotes (lower-case keys)."""
    out: dict[str, str] = {}
    depth, q, start = 0, False, None
    for i, ch in enumerate(value):
        if ch == '"':
            q = not q
        elif not q and ch == "<":
            depth += 1
        elif not q and ch == ">":
            depth = max(0, depth - 1)
        elif not q and not depth and ch == ";":
            start = i
            break
    if start is None:
        return out
    for part in value[start + 1:].split(";"):
        if not part.strip():
            continue
        k, _, v = part.partition("=")
        out[k.strip().lower()] = v.strip().strip('"')
    return out


def via_info(msg: Message) -> dict[str, str]:
    """Params of the top Via: received, rport, branch."""
    vias = msg.values("via")
    return header_params(vias[0]) if vias else {}


def contact_info(value: str) -> dict:
    m = re.search(r"<?sip:(?:([^@>;\s]+)@)?([^:;>\s]+)(?::(\d+))?", value, re.I)
    p = header_params(value)
    if m is None:
        return {"raw": value, "user": "", "host": "", "port": 5060, "expires": p.get("expires")}
    return {"raw": value, "user": m.group(1) or "", "host": m.group(2),
            "port": int(m.group(3) or 5060), "expires": p.get("expires")}


# --- digest authentication (RFC 2617, MD5) ---

class UnsupportedChallenge(Exception):
    def __init__(self, algorithm: str):
        super().__init__(f"unsupported digest algorithm: {algorithm}")
        self.algorithm = algorithm


@dataclass
class Challenge:
    realm: str = ""
    nonce: str = ""
    opaque: str | None = None
    algorithm: str = "MD5"
    qop: list[str] = field(default_factory=list)
    stale: bool = False
    domain: str | None = None
    auth_header: str = "Authorization"   # answer header for this challenge
    scheme: str = "Digest"


_PARAM = re.compile(r'\s*([A-Za-z0-9_\-]+)\s*=\s*("(?:[^"\\]|\\.)*"|[^,\s]*)\s*(?:,|$)')


def parse_auth_params(value: str) -> tuple[str, dict[str, str]]:
    value = value.strip()
    scheme, _, rest = value.partition(" ")
    params: dict[str, str] = {}
    pos = 0
    while pos < len(rest):
        m = _PARAM.match(rest, pos)
        if not m:
            break
        v = m.group(2)
        if v.startswith('"'):
            v = re.sub(r"\\(.)", r"\1", v[1:-1])
        params[m.group(1).lower()] = v
        pos = m.end()
    return scheme, params


def parse_challenges(msg: Message) -> list[Challenge]:
    out = []
    for hname, ans in (("www-authenticate", "Authorization"),
                       ("proxy-authenticate", "Proxy-Authorization")):
        for raw in msg.get_all(hname):
            scheme, p = parse_auth_params(raw)
            if scheme.lower() != "digest":
                continue
            out.append(Challenge(
                realm=p.get("realm", ""), nonce=p.get("nonce", ""), opaque=p.get("opaque"),
                algorithm=p.get("algorithm", "MD5"),
                qop=[q.strip().lower() for q in p.get("qop", "").split(",") if q.strip()],
                stale=p.get("stale", "").lower() == "true", domain=p.get("domain"),
                auth_header=ans, scheme=scheme))
    return out


def pick_challenge(challenges: list[Challenge]) -> Challenge:
    """First MD5 challenge; raise UnsupportedChallenge if only other algorithms exist."""
    for c in challenges:
        if c.algorithm.upper() == "MD5":
            return c
    if challenges:
        raise UnsupportedChallenge(challenges[0].algorithm)
    raise ValueError("no digest challenge")


def _md5(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def digest_response(username: str, realm: str, password: str, method: str, uri: str,
                    nonce: str, qop: str | None = None, nc: str = "00000001",
                    cnonce: str = "") -> str:
    ha1 = _md5(f"{username}:{realm}:{password}")
    ha2 = _md5(f"{method}:{uri}")
    if qop:
        return _md5(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}")
    return _md5(f"{ha1}:{nonce}:{ha2}")


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_authorization(ch: Challenge, username: str, password: str, method: str,
                        uri: str, nc: int = 1, cnonce: str | None = None) -> str:
    if ch.algorithm.upper() != "MD5":
        raise UnsupportedChallenge(ch.algorithm)
    qop = None
    if ch.qop:
        if "auth" not in ch.qop:
            raise UnsupportedChallenge("qop=" + ",".join(ch.qop))
        qop = "auth"
    ncs = f"{nc:08x}"
    cn = cnonce if cnonce is not None else secrets.token_hex(8)
    resp = digest_response(username, ch.realm, password, method, uri, ch.nonce, qop, ncs, cn)
    parts = [f"username={_q(username)}", f"realm={_q(ch.realm)}", f"nonce={_q(ch.nonce)}",
             f"uri={_q(uri)}", f"response={_q(resp)}", "algorithm=MD5"]
    if qop:
        parts += [f"cnonce={_q(cn)}", ]
    if ch.opaque is not None:
        parts.append(f"opaque={_q(ch.opaque)}")
    if qop:
        parts += ["qop=auth", f"nc={ncs}"]
    return "Digest " + ", ".join(parts)
