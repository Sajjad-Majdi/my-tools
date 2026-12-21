"""Thinker: decisions from a fake model server, timeouts, turning off after repeated failures."""
import asyncio
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from phone_agent.agent.spec import Agent
from phone_agent.agent.thinker import Thinker, ThinkerConfig

REPLY = {"action": "end_call", "hint": "wrap up", "end_reason": "goodbye said", "task_status": "open",
         "message": {"caller_name": "رضا", "message": "قرارداد", "callback_number": "", "urgent": True}}


class Fake(BaseHTTPRequestHandler):
    delay = 0.0
    status = 200
    seen = []

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        Fake.seen.append(json.loads(self.rfile.read(n)))
        time.sleep(Fake.delay)
        body = json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps(REPLY)}]}}]}).encode()
        self.send_response(Fake.status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class ThinkerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def _run(self, delay=0.0, status=200, timeout=1.0, wait=4.0):
        Fake.delay, Fake.status, Fake.seen = delay, status, []
        got, events = [], []
        cfg = ThinkerConfig(enabled=True, model="m", timeout_s=timeout, min_gap_s=0.2, debounce_ms=100)
        th = Thinker(cfg, self.base, "x-goog-api-key", "t", Agent(name="a", owner="O", system_prompt="job"),
                     "inbound", "", got.append, events.append)
        th.t0 -= 5   # skip the 2 s start quiet time

        async def main():
            task = asyncio.create_task(th.run())
            await asyncio.sleep(0.2)
            th.feed("caller", "t1", "سلام، رضا هستم", True)
            await asyncio.sleep(wait)
            await th.close()
            task.cancel()
        asyncio.run(main())
        return th, got, events

    def test_decision_arrives(self):
        th, got, _ = self._run()
        self.assertTrue(got)
        d = got[0]
        self.assertEqual(d.action, "end_call")
        self.assertEqual(d.message["caller_name"], "رضا")
        self.assertIn("رضا هستم", Fake.seen[0]["contents"][0]["parts"][0]["text"])
        self.assertEqual(th.summary()["ok"], len(got))

    def test_timeout_drops_result(self):
        th, got, _ = self._run(delay=1.5, timeout=0.5, wait=2.5)
        self.assertFalse(got)
        self.assertGreaterEqual(th.summary()["timeouts"], 1)

    def test_off_after_failures(self):
        th, got, events = self._run(status=500, wait=1.0)
        for _ in range(5):
            th._fail("x")
        self.assertTrue(th.off)
        self.assertTrue(any("thinker off" in e for e in events))


if __name__ == "__main__":
    unittest.main()
