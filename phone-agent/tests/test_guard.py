import copy
import tempfile
import unittest
from pathlib import Path

from phone_agent import config as C
from phone_agent import guard as G

NUM = "09120000001"   # fake test number


def make_cfg(tmp, **guard):
    cfg = C.load(Path(tmp) / "none.toml")
    cfg["paths"]["data_dir"] = str(Path(tmp) / "data")
    cfg["guard"]["allowed_numbers"] = [NUM]
    cfg["guard"].update(guard)
    return cfg


class Normalise(unittest.TestCase):
    def test_forms(self):
        for raw in ("+989120000001", "00989120000001", "9120000001", "0912 000 0001", "0912-000-0001"):
            self.assertEqual(G.normalise(raw), NUM, raw)

    def test_other_country_and_garbage(self):
        self.assertEqual(G.normalise("+441234567890"), "00441234567890")
        self.assertEqual(G.normalise("abc"), "")
        self.assertEqual(G.normalise(""), "")


class Rules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_cfg(self.tmp.name)

    def rule(self, number, cfg=None, now=1000.0):
        return G.check(number, cfg or self.cfg, now=now)

    def test_allowed(self):
        d = self.rule("+989120000001")
        self.assertTrue(d.allowed)
        self.assertEqual(d.number, NUM)

    def test_not_in_allow_list(self):
        self.assertEqual(self.rule("09129999999").rule, "not_allowed")

    def test_allow_any_national(self):
        cfg = make_cfg(self.tmp.name, allow_any_national=True)
        self.assertTrue(self.rule("09129999999", cfg).allowed)

    def test_international_refused_even_if_listed(self):
        cfg = make_cfg(self.tmp.name, allowed_numbers=["0044123456789"], allow_any_national=True)
        self.assertEqual(self.rule("0044123456789", cfg).rule, "international")
        self.assertEqual(self.rule("+44123456789", cfg).rule, "international")

    def test_too_short(self):
        cfg = make_cfg(self.tmp.name, allowed_numbers=["110", "1234567"], allow_any_national=True)
        self.assertEqual(self.rule("110", cfg).rule, "too_short")
        self.assertEqual(self.rule("1234567", cfg).rule, "too_short")

    def test_premium(self):
        cfg = make_cfg(self.tmp.name, allowed_numbers=["09091234567"], allow_any_national=True)
        self.assertEqual(self.rule("09091234567", cfg).rule, "premium")
        self.assertEqual(self.rule("+989091234567", cfg).rule, "premium")

    def test_invalid(self):
        self.assertEqual(self.rule("sip:evil@host").rule, "invalid")

    def test_hourly_daily_session_caps(self):
        cfg = make_cfg(self.tmp.name, max_calls_per_hour=2, max_calls_per_day=3, max_sessions_per_day=1)
        now = 100000.0
        G.record_call(cfg, now - 10)
        G.record_call(cfg, now - 20)
        self.assertEqual(G.check(NUM, cfg, now=now).rule, "hourly_cap")
        # two hours later only the daily cap is left to fill
        later = now + 7200
        self.assertTrue(G.check(NUM, cfg, now=later).allowed)
        G.record_call(cfg, later)
        self.assertEqual(G.check(NUM, cfg, now=later).rule, "daily_cap")
        # a day later all is free again
        self.assertTrue(G.check(NUM, cfg, now=later + 90000).allowed)
        G.record_session(cfg, later)
        cfg2 = copy.deepcopy(cfg)
        cfg2["guard"]["max_calls_per_day"] = 99
        self.assertEqual(G.check(NUM, cfg2, now=later + 3700).rule, "session_budget")
        self.assertTrue(G.check(NUM, cfg2, now=later + 3700, need_session=False).allowed)

    def test_counter_file_has_no_numbers(self):
        G.record_call(self.cfg, 5.0)
        text = (C.data_dir(self.cfg) / "guard.json").read_text()
        self.assertNotIn(NUM, text)

    def test_refusal_is_logged(self):
        self.rule("09129999999")
        log = (C.data_dir(self.cfg) / "logs" / "guard.log").read_text()
        self.assertIn("rule=not_allowed", log)


if __name__ == "__main__":
    unittest.main()
