import re
import unittest

from phone_agent.probe import sipmsg as S

# RFC 2617 section 3.5 example
RFC = dict(username="Mufasa", realm="testrealm@host.com", password="Circle Of Life",
           method="GET", uri="/dir/index.html", nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093")

REGISTER_401 = (
    "SIP/2.0 401 Unauthorized\r\n"
    "v: SIP/2.0/UDP 10.0.0.2:5070;branch=z9hG4bKabc;rport=5070;received=203.0.113.9\r\n"
    "f: <sip:u@example.test>;tag=aa\r\n"
    "t: <sip:u@example.test>;tag=bb\r\n"
    "i: cid-1@host\r\n"
    "CSeq: 1 REGISTER\r\n"
    'WWW-Authenticate: Digest realm="example.test", nonce="n0nce", '
    'opaque="op;aque", algorithm=MD5, qop="auth,auth-int", stale=false\r\n'
    "l: 0\r\n\r\n"
)


class DigestVectors(unittest.TestCase):
    def test_rfc2617_qop_auth(self):
        r = S.digest_response(RFC["username"], RFC["realm"], RFC["password"], RFC["method"],
                              RFC["uri"], RFC["nonce"], "auth", "00000001", "0a4f113b")
        self.assertEqual(r, "6629fae49393a05397450978507c4ef1")

    def test_no_qop_legacy(self):
        r = S.digest_response(RFC["username"], RFC["realm"], RFC["password"], RFC["method"],
                              RFC["uri"], RFC["nonce"])
        self.assertEqual(r, "670fd8c2df070c60b045671b8b24ff02")

    def test_build_authorization_matches_vector(self):
        ch = S.Challenge(realm=RFC["realm"], nonce=RFC["nonce"], qop=["auth"],
                         opaque="5ccc069c403ebaf9f0171e9517f40e41")
        hdr = S.build_authorization(ch, RFC["username"], RFC["password"], "GET", RFC["uri"],
                                    nc=1, cnonce="0a4f113b")
        self.assertIn('response="6629fae49393a05397450978507c4ef1"', hdr)
        self.assertIn("nc=00000001", hdr)
        self.assertIn("qop=auth", hdr)
        self.assertIn('opaque="5ccc069c403ebaf9f0171e9517f40e41"', hdr)
        self.assertIn('cnonce="0a4f113b"', hdr)
        self.assertNotIn("Circle", hdr)

    def test_challenge_parse(self):
        m = S.parse(REGISTER_401)
        chs = S.parse_challenges(m)
        self.assertEqual(len(chs), 1)
        c = chs[0]
        self.assertEqual((c.realm, c.nonce, c.opaque, c.algorithm), ("example.test", "n0nce", "op;aque", "MD5"))
        self.assertEqual(c.qop, ["auth", "auth-int"])
        self.assertFalse(c.stale)
        self.assertEqual(c.auth_header, "Authorization")

    def test_stale_and_proxy(self):
        m = S.parse('SIP/2.0 407 Proxy Authentication Required\r\nCSeq: 2 REGISTER\r\n'
                    'Proxy-Authenticate: Digest realm="r", nonce="x", stale=TRUE\r\n\r\n')
        c = S.pick_challenge(S.parse_challenges(m))
        self.assertTrue(c.stale)
        self.assertEqual(c.auth_header, "Proxy-Authorization")

    def test_aka_unsupported(self):
        m = S.parse('SIP/2.0 401 Unauthorized\r\nCSeq: 1 REGISTER\r\n'
                    'WWW-Authenticate: Digest realm="r", nonce="x", algorithm=AKAv1-MD5\r\n\r\n')
        with self.assertRaises(S.UnsupportedChallenge):
            S.pick_challenge(S.parse_challenges(m))

    def test_md5_chosen_among_several(self):
        m = S.parse('SIP/2.0 401 Unauthorized\r\nCSeq: 1 REGISTER\r\n'
                    'WWW-Authenticate: Digest realm="r", nonce="a", algorithm=SHA-256\r\n'
                    'WWW-Authenticate: Digest realm="r", nonce="b", algorithm=MD5\r\n\r\n')
        self.assertEqual(S.pick_challenge(S.parse_challenges(m)).nonce, "b")


class Parse(unittest.TestCase):
    def test_response_compact_and_case(self):
        m = S.parse(REGISTER_401)
        self.assertFalse(m.is_request)
        self.assertEqual(m.status, 401)
        self.assertEqual(m.reason, "Unauthorized")
        self.assertEqual(m.call_id, "cid-1@host")
        self.assertEqual(m.cseq, (1, "REGISTER"))
        self.assertEqual(m.get("FROM"), "<sip:u@example.test>;tag=aa")
        self.assertEqual(m.get("Via"), m.get("v"))
        vi = S.via_info(m)
        self.assertEqual((vi["received"], vi["rport"]), ("203.0.113.9", "5070"))

    def test_multiple_via_and_contact(self):
        raw = ("SIP/2.0 200 OK\r\nVia: SIP/2.0/UDP a:1;branch=z9hG4bK1, SIP/2.0/UDP b:2;branch=z9hG4bK2\r\n"
               "Via: SIP/2.0/UDP c:3\r\nCSeq: 2 REGISTER\r\n"
               'Contact: <sip:u@1.1.1.1:5070>;expires=60, "x, y" <sip:u@2.2.2.2:5060>;expires=300\r\n'
               "m: <sip:u@3.3.3.3>\r\n\r\n")
        m = S.parse(raw)
        self.assertEqual(len(m.values("via")), 3)
        self.assertEqual(len(m.values("contact")), 3)
        c = S.contact_info(m.values("contact")[0])
        self.assertEqual((c["user"], c["host"], c["port"], c["expires"]), ("u", "1.1.1.1", 5070, "60"))
        self.assertEqual(S.contact_info(m.values("contact")[2])["port"], 5060)

    def test_folded_header_and_body(self):
        raw = "INVITE sip:x@y SIP/2.0\r\nSubject: a\r\n b\r\nl: 3\r\n\r\nabcdef"
        m = S.parse(raw)
        self.assertTrue(m.is_request)
        self.assertEqual(m.method, "INVITE")
        self.assertEqual(m.get("subject"), "a b")
        self.assertEqual(m.body, b"abc")

    def test_bad_start_line(self):
        with self.assertRaises(ValueError):
            S.parse("garbage\r\n\r\n")

    def test_round_trip(self):
        hdrs = [("Via", "SIP/2.0/UDP h:1;rport;branch=z9hG4bKx"), ("From", "<sip:a@b>;tag=1"),
                ("To", "<sip:a@b>"), ("Call-ID", "c1"), ("CSeq", "1 OPTIONS")]
        raw = S.build_request("OPTIONS", "sip:b", hdrs)
        m = S.parse(raw)
        self.assertEqual(m.method, "OPTIONS")
        self.assertEqual(m.uri, "sip:b")
        self.assertEqual(m.get("content-length"), "0")
        self.assertEqual(S.parse(m.to_bytes()).headers, m.headers)

    def test_build_response_copies_dialog_headers(self):
        req = S.parse("INVITE sip:u@h SIP/2.0\r\nVia: SIP/2.0/UDP a:1;branch=z9hG4bK1\r\n"
                      "Via: SIP/2.0/UDP b:2\r\nFrom: <sip:p@q>;tag=f\r\nTo: <sip:u@h>\r\n"
                      "Call-ID: zz\r\nCSeq: 7 INVITE\r\n\r\n")
        r = S.parse(S.build_response(req, 486, "Busy Here", to_tag="tt"))
        self.assertEqual(r.status, 486)
        self.assertEqual(len(r.get_all("via")), 2)
        self.assertEqual(r.get("to"), "<sip:u@h>;tag=tt")
        self.assertEqual(r.cseq, (7, "INVITE"))

    def test_branch_and_ids(self):
        self.assertTrue(re.fullmatch(r"z9hG4bK[0-9a-f]{16}", S.new_branch()))
        self.assertNotEqual(S.new_branch(), S.new_branch())


class ContactStar(unittest.TestCase):
    def test_star_contact_refused(self):
        for v in ("*", " * ", "*;expires=0"):
            with self.assertRaises(ValueError):
                S.build_request("REGISTER", "sip:x", [("Contact", v)])


if __name__ == "__main__":
    unittest.main()
