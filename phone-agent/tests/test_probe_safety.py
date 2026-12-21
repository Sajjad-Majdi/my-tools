"""Probe safety tests against a fake UDP server on 127.0.0.1 (never the real host)."""
import re
import socket
import struct
import tempfile
import threading
import tomllib
import unittest
from pathlib import Path

from phone_agent import config as C
from phone_agent.probe import sipmsg as S
from phone_agent.probe import steps as P

USER = "7000001"                 # fake
PASSWORD = "pw-for-test-1234"    # fake
ENV = {"ASIATECH_SIP_USER": USER, "ASIATECH_SIP_PASSWORD": PASSWORD}
NONCE = "fakenonce0123456789"
REALM = "fake.test"
CHALLENGE = f'Digest realm="{REALM}", nonce="{NONCE}", algorithm=MD5, qop="auth", opaque="opq"'


class FakeSip:
    """UDP server; handler(msg, addr) returns a list of datagrams to send back."""

    def __init__(self, handler):
        self.handler = handler
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.1)
        self.port = self.sock.getsockname()[1]
        self.received: list[S.Message] = []
        self.sources: list[int] = []
        self._stop = False
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _run(self):
        while not self._stop:
            try:
                raw, addr = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                return
            msg = S.parse(raw)
            self.received.append(msg)
            self.sources.append(addr[1])
            for out in self.handler(msg, addr) or []:
                self.sock.sendto(out, addr)

    def stop(self):
        self._stop = True
        self.t.join(1)
        self.sock.close()

    def requests(self, method=None):
        return [m for m in self.received if m.is_request and (method is None or m.method == method)]


def auth_ok(msg: S.Message) -> bool:
    a = msg.get("authorization")
    if not a:
        return False
    _, p = S.parse_auth_params(a)
    exp = S.digest_response(p["username"], REALM, PASSWORD, "REGISTER", p["uri"], NONCE,
                            "auth", p["nc"], p["cnonce"])
    return p["response"] == exp


def reply(req, status, reason, extra=()):
    return S.build_response(req, status, reason, list(extra), to_tag="srv")


def contacts_of(req) -> list[str]:
    return req.values("contact")


def behave(mode: str):
    """Fake registrar. mode: 'good' | 'forbid' | 'silent' | 'multi'."""
    def h(req, addr):
        if mode == "silent":
            return []
        if req.method == "OPTIONS":
            return [reply(req, 200, "OK", [("Server", "fake"), ("Allow", "REGISTER, OPTIONS")])]
        if req.method != "REGISTER":
            return []
        if not req.get("authorization"):
            return [reply(req, 401, "Unauthorized", [("WWW-Authenticate", CHALLENGE)])]
        if mode == "forbid" or not auth_ok(req):
            return [reply(req, 403, "Forbidden")]
        cs = [("Contact", c) for c in contacts_of(req)]
        if mode == "multi":
            cs.append(("Contact", "<sip:%s@192.0.2.50:5060>;expires=3000" % USER))
            cs = cs[::-1]
        if not contacts_of(req):
            cs = [("Contact", "<sip:%s@192.0.2.50:5060>;expires=3000" % USER)]
        return [reply(req, 200, "OK", cs)]
    return h


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.servers = []
        self.lines: list[str] = []

    def tearDown(self):
        for s in self.servers:
            s.stop()

    def server(self, mode_or_handler):
        h = behave(mode_or_handler) if isinstance(mode_or_handler, str) else mode_or_handler
        s = FakeSip(h)
        self.servers.append(s)
        return s

    def cfg(self, srv, **sip):
        cfg = C.load(Path(self.tmp.name) / "none.toml")
        cfg["paths"]["data_dir"] = str(Path(self.tmp.name) / "data")
        cfg["sip"].update(host="127.0.0.1", port=srv.port, domain=REALM, local_port=0,
                          bind_ip="127.0.0.1", local_ip="127.0.0.1")
        cfg["sip"].update(sip)
        return cfg

    def run_step(self, srv, step, env=ENV, **kw):
        cfg = kw.pop("cfg", None) or self.cfg(srv)
        return P.run(step, cfg, env=env, out=self.lines.append, timeout=1.0, t1=0.05, **kw)

    def log_text(self, cfg) -> str:
        files = sorted((C.data_dir(cfg) / "probe").glob("*.log"))
        return "\n".join(f.read_text(encoding="utf-8") for f in files)


class NoContactAndHeaders(Base):
    def test_challenge_has_no_contact_or_auth(self):
        srv = self.server("good")
        self.assertEqual(self.run_step(srv, "challenge"), 0)
        reqs = srv.requests("REGISTER")
        self.assertEqual(len(reqs), 1)
        self.assertIsNone(reqs[0].get("contact"))
        self.assertIsNone(reqs[0].get("authorization"))
        via = reqs[0].get("via")
        self.assertRegex(via, r"^SIP/2\.0/UDP 127\.0\.0\.1:\d+;rport;branch=z9hG4bK[0-9a-f]+$")
        self.assertTrue(any("realm=" in l and "algorithm=MD5" in l for l in self.lines))

    def test_fetch_has_no_contact_and_password_is_right(self):
        srv = self.server("good")
        self.assertEqual(self.run_step(srv, "fetch"), 0)
        reqs = srv.requests("REGISTER")
        self.assertEqual(len(reqs), 2)
        for r in reqs:
            self.assertIsNone(r.get("contact"))
            self.assertNotIn(b"Contact: *", r.to_bytes())
        self.assertTrue(auth_ok(reqs[1]))
        self.assertEqual(reqs[0].call_id, reqs[1].call_id)
        self.assertEqual(reqs[1].cseq[0], reqs[0].cseq[0] + 1)
        self.assertTrue(any("password is right" in l for l in self.lines))

    def test_options_plain(self):
        srv = self.server("good")
        self.assertEqual(self.run_step(srv, "options"), 0)
        r = srv.requests("OPTIONS")[0]
        self.assertIsNone(r.get("authorization"))
        self.assertIsNone(r.get("contact"))
        self.assertTrue(any("status: 200" in l for l in self.lines))

    def test_source_port_never_5060(self):
        srv = self.server("good")
        cfg = self.cfg(srv, local_port=5060)
        self.assertEqual(self.run_step(srv, "options", cfg=cfg), 1)
        self.assertEqual(srv.received, [])

    def test_default_local_port_is_5070(self):
        self.assertEqual(C.load(Path(self.tmp.name) / "none.toml")["sip"]["local_port"], 5070)

    def test_retransmit_then_give_up(self):
        srv = self.server("silent")
        self.assertEqual(self.run_step(srv, "options"), 2)
        self.assertEqual(len(srv.requests("OPTIONS")), 4)   # 1 send + 3 retransmits
        self.assertEqual(len({m.get("via") for m in srv.requests("OPTIONS")}), 1)  # same branch


class Lockout(Base):
    def test_third_failure_refused_without_sending(self):
        srv = self.server("forbid")
        cfg = self.cfg(srv)
        self.assertEqual(self.run_step(srv, "fetch", cfg=cfg), 0)   # failure 1
        self.assertEqual(self.run_step(srv, "fetch", cfg=cfg), 0)   # failure 2
        n = len(srv.received)
        self.assertEqual(self.run_step(srv, "fetch", cfg=cfg), 1)   # refused
        self.assertEqual(len(srv.received), n)
        self.assertTrue(any("lockout guard" in l for l in self.lines))
        for step in ("register", "unregister"):
            self.run_step(srv, step, cfg=cfg)
        self.assertEqual(len(srv.received), n)

    def test_challenge_still_allowed_when_budget_used(self):
        srv = self.server("forbid")
        cfg = self.cfg(srv)
        self.run_step(srv, "fetch", cfg=cfg)
        self.run_step(srv, "fetch", cfg=cfg)
        self.assertEqual(self.run_step(srv, "challenge", cfg=cfg), 0)

    def test_budget_counts_only_authenticated_failures(self):
        srv = self.server("good")
        cfg = self.cfg(srv)
        for _ in range(4):
            self.run_step(srv, "fetch", cfg=cfg)
        self.assertEqual(P.State(C.data_dir(cfg) / "probe" / "state.json").used(), 0)

    def test_window_expires_after_24h(self):
        now = [1000.0]
        st = P.State(Path(self.tmp.name) / "s.json", clock=lambda: now[0])
        t1 = st.reserve(); st.fail(t1)
        now[0] += 10
        t2 = st.reserve(); st.fail(t2)
        with self.assertRaises(P.LockoutRefused):
            st.reserve()
        now[0] += 24 * 3600
        st.reserve()

    def test_second_username_form_refused_same_day(self):
        srv = self.server("forbid")
        cfg = self.cfg(srv)
        self.run_step(srv, "fetch", cfg=cfg)
        n = len(srv.received)
        self.assertEqual(self.run_step(srv, "fetch", cfg=cfg, auth_user="other"), 1)
        self.assertEqual(len(srv.received), n)

    def test_stale_retry_not_counted(self):
        calls = {"n": 0}

        def h(req, addr):
            if not req.get("authorization"):
                return [reply(req, 401, "Unauthorized", [("WWW-Authenticate", CHALLENGE)])]
            calls["n"] += 1
            if calls["n"] == 1:
                return [reply(req, 401, "Unauthorized", [("WWW-Authenticate", CHALLENGE + ", stale=true")])]
            return [reply(req, 200, "OK")]
        srv = self.server(h)
        cfg = self.cfg(srv)
        self.assertEqual(self.run_step(srv, "fetch", cfg=cfg), 0)
        self.assertEqual(P.State(C.data_dir(cfg) / "probe" / "state.json").used(), 0)


class Secrets(Base):
    def test_secret_step_prints_no_value(self):
        srv = self.server("good")
        self.assertEqual(self.run_step(srv, "secret"), 0)
        blob = "\n".join(self.lines)
        self.assertNotIn(PASSWORD, blob)
        self.assertIn('"length": %d' % len(PASSWORD), blob)
        self.assertIn('"all_same_char": false', blob)
        self.assertIn('"looks_masked": false', blob)
        self.assertEqual(srv.received, [])
        self.assertNotIn(PASSWORD, self.log_text(self.cfg(srv)))

    def test_secret_step_detects_mask(self):
        srv = self.server("good")
        for masked in ("********", "\u25cf" * 8, "xxxxxxxx"):
            self.lines.clear()
            self.run_step(srv, "secret", env={**ENV, "ASIATECH_SIP_PASSWORD": masked})
            blob = "\n".join(self.lines)
            self.assertIn('"looks_masked": true', blob)
            self.assertIn('"all_same_char": true', blob)

    def test_secret_unset(self):
        srv = self.server("good")
        self.assertEqual(self.run_step(srv, "secret", env={}), 0)
        self.assertIn('"set": false', "\n".join(self.lines))

    def test_logs_mask_response_and_hide_password(self):
        srv = self.server("good")
        cfg = self.cfg(srv)
        self.run_step(srv, "fetch", cfg=cfg)
        sent = srv.requests("REGISTER")[1]
        _, p = S.parse_auth_params(sent.get("authorization"))
        text = self.log_text(cfg)
        self.assertIn("Authorization:", text)
        self.assertNotIn(p["response"], text)
        self.assertRegex(text, r'response="\*\*\*"')
        self.assertNotIn(PASSWORD, text)
        self.assertNotIn(PASSWORD, "\n".join(self.lines))
        self.assertNotIn(p["response"], "\n".join(self.lines))

    def test_missing_env_sends_nothing(self):
        srv = self.server("good")
        self.assertEqual(self.run_step(srv, "fetch", env={}), 1)
        self.assertEqual(srv.received, [])

    def test_redact_helper(self):
        t = 'Authorization: Digest username="u", response="0123456789abcdef0123456789abcdef", nc=1'
        self.assertNotIn("0123456789abcdef", C.redact(t))
        self.assertNotIn("sekret99", C.redact("hello sekret99 end", secrets=["sekret99"]))
        self.assertNotIn("tok123", C.redact("x-goog-api-key: tok123"))


class Register(Base):
    def test_register_multi_then_unregister(self):
        srv = self.server("multi")
        cfg = self.cfg(srv)
        self.assertEqual(self.run_step(srv, "register", cfg=cfg, expires=60, listen=0), 0)
        reqs = srv.requests("REGISTER")
        self.assertEqual(len(reqs), 2)
        self.assertIsNone(reqs[0].get("contact"))            # challenge fetch has no Contact
        c = reqs[1].get("contact")
        self.assertRegex(c, rf"^<sip:{USER}@127\.0\.0\.1:\d+>;expires=60$")
        self.assertTrue(any("verdict: multi" in l for l in self.lines))
        saved = P.State(C.data_dir(cfg) / "probe" / "state.json").get_register()
        self.assertEqual(saved["call_id"], reqs[0].call_id)
        self.assertEqual(saved["cseq"], reqs[1].cseq[0])

        self.run_step(srv, "unregister", cfg=cfg)
        un = srv.requests("REGISTER")[2:]
        self.assertEqual(len(un), 2)
        self.assertTrue(all(r.call_id == reqs[0].call_id for r in un))
        self.assertEqual(un[0].cseq[0], saved["cseq"] + 1)
        self.assertTrue(auth_ok(un[1]))
        for r in un:
            self.assertRegex(r.get("contact"), r"expires=0$")
            self.assertNotIn("*", r.get("contact"))
        self.assertIsNone(P.State(C.data_dir(cfg) / "probe" / "state.json").get_register())

    def test_register_replace_verdict(self):
        srv = self.server("good")
        self.run_step(srv, "register", expires=60, listen=0)
        self.assertTrue(any("verdict: replace" in l for l in self.lines))

    def test_unregister_without_register_sends_nothing(self):
        srv = self.server("good")
        self.assertEqual(self.run_step(srv, "unregister"), 1)
        self.assertEqual(srv.received, [])

    def test_incoming_invite_answered_486(self):
        def h(req, addr):
            out = behave("good")(req, addr)
            if req.get("authorization"):
                inv = ("INVITE sip:%s@127.0.0.1 SIP/2.0\r\nVia: SIP/2.0/UDP 127.0.0.1:9;branch=z9hG4bKinv\r\n"
                       "From: <sip:caller@x>;tag=c\r\nTo: <sip:%s@x>\r\nCall-ID: inv1\r\n"
                       "CSeq: 1 INVITE\r\n\r\n" % (USER, USER)).encode()
                out.append(inv)
            return out
        srv = self.server(h)
        self.assertEqual(self.run_step(srv, "register", expires=60, listen=0.6), 0)
        deadline_ok = any(m.status == 486 for m in srv.received if not m.is_request)
        self.assertTrue(deadline_ok)
        self.assertTrue(any("incoming INVITE" in l and "486" in l for l in self.lines))

    def test_min_expires_423_stops(self):
        def h(req, addr):
            if not req.get("authorization"):
                return [reply(req, 401, "Unauthorized", [("WWW-Authenticate", CHALLENGE)])]
            return [reply(req, 423, "Interval Too Brief", [("Min-Expires", "900")])]
        srv = self.server(h)
        self.assertEqual(self.run_step(srv, "register", expires=60, listen=0), 0)
        self.assertTrue(any("Min-Expires > 300" in l for l in self.lines))
        self.assertEqual(len(srv.requests("REGISTER")), 2)   # no automatic retry
        self.assertEqual(P.State(C.data_dir(self.cfg(srv)) / "probe" / "state.json").used(), 0)

    def test_aka_stops(self):
        def h(req, addr):
            return [reply(req, 401, "Unauthorized",
                          [("WWW-Authenticate", 'Digest realm="r", nonce="n", algorithm=AKAv1-MD5')])]
        srv = self.server(h)
        self.run_step(srv, "fetch")
        self.assertTrue(any("5.2" in l for l in self.lines))
        self.assertEqual(len(srv.requests("REGISTER")), 1)


class Dns(Base):
    def test_srv_via_fake_resolver(self):
        ds = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        ds.bind(("127.0.0.1", 0))
        ds.settimeout(0.1)
        port = ds.getsockname()[1]
        stop = []

        def serve():
            while not stop:
                try:
                    data, addr = ds.recvfrom(512)
                except socket.timeout:
                    continue
                except OSError:
                    return
                qid = data[:2]
                qtype = struct.unpack(">H", data[-4:-2])[0]
                question = data[12:]
                if qtype == 33:
                    target = b"\x03sip\x04test\x00"
                    rd = struct.pack(">HHH", 10, 5, 5060) + target
                    ans = b"\xc0\x0c" + struct.pack(">HHIH", 33, 1, 60, len(rd)) + rd
                    hdr = qid + struct.pack(">HHHHH", 0x8180, 1, 1, 0, 0)
                else:
                    ans = b""
                    hdr = qid + struct.pack(">HHHHH", 0x8183, 1, 0, 0, 0)
                ds.sendto(hdr + question + ans, addr)
        t = threading.Thread(target=serve, daemon=True)
        t.start()
        try:
            srv = self.server("good")
            cfg = self.cfg(srv)
            p = P.Probe(cfg, env=ENV, out=self.lines.append, resolvers=["127.0.0.1"], dns_port=port)
            res = p.step_dns()
        finally:
            stop.append(1)
            t.join(1)
            ds.close()
        self.assertEqual(res["a"], ["127.0.0.1"])
        self.assertEqual(res["srv"][0]["target"], "sip.test")
        self.assertEqual(res["srv"][0]["port"], 5060)


class ConfigFiles(unittest.TestCase):
    def test_example_matches_defaults(self):
        path = Path(__file__).resolve().parent.parent / "config.example.toml"
        with open(path, "rb") as f:
            ex = tomllib.load(f)
        self.assertEqual(ex, C.DEFAULTS)
        self.assertEqual(C.DEFAULTS["sip"]["user_env"], "ASIATECH_SIP_USER")
        self.assertEqual(C.DEFAULTS["sip"]["password_env"], "ASIATECH_SIP_PASSWORD")
        self.assertEqual(C.DEFAULTS["live"]["token_env"], "GEMINI_GATE_TOKEN")
        self.assertFalse(re.search(r"\b0?9\d{9}\b", path.read_text()))

    def test_domain_defaults_to_host(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.toml"
            p.write_text('[sip]\nhost = "h.example"\n')
            self.assertEqual(C.load(p)["sip"]["domain"], "h.example")


if __name__ == "__main__":
    unittest.main()
