"""Daily key limit: the refused key is remembered and the call goes on with the next key."""
import asyncio
import json
import tempfile
import time
from pathlib import Path

import websockets

from phone_agent.agent.spec import Agent
from phone_agent.audio import audiosocket
from phone_agent.call.session import CallOptions, CallSession
from phone_agent.call.store import CallStore
from phone_agent.live.client import LiveConfig
from phone_agent.live.keys import KeyBook, is_quota, open_live, retry_seconds
from tests.fake_live import FakeLive
from tests.test_call_session import _fake_asterisk

MSG = "Rate limit exceeded for model x (limit: 5 requests per day on Free Tier). Please retry in 10h59m53s or upgrade"


class QuotaLive(FakeLive):
    """Keys in `empty` are refused after interaction.create, like the real server."""
    empty: set = set()

    async def start(self):
        def head(conn, req, resp):
            resp.headers["x-gate-key-id"] = req.headers.get("x-gate-pin", "K0")
            return resp
        self.server = await websockets.serve(self._handle, "127.0.0.1", 0, process_response=head)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def _handle(self, ws):
        if ws.request.headers.get("x-gate-pin", "K0") in self.empty:
            async for raw in ws:
                if json.loads(raw).get("event_type") == "interaction.create":
                    await ws.send(json.dumps({"event_type": "error", "error": {"message": MSG}}))
                    await ws.close(1011, "limit")
                    return
        else:
            await super()._handle(ws)


def _call(empty: set):
    async def run(tmp: Path):
        fake = QuotaLive(tool_call=True)
        fake.empty = empty
        await fake.start()
        book, out = KeyBook(tmp / "keys.json"), {}
        book.names = ["K1", "K2", "K3"]
        got = {"frames_in": 0, "bytes_in": 0, "hangup_from_bridge": False}

        async def on_call(conn):
            live = await open_live(LiveConfig(base_url=fake.url, token="gt_x" * 5), book)
            s = CallSession(conn, live, Agent(name="t"), CallStore(tmp, "inbound"), "inbound", opts=CallOptions())
            s.keys = book
            out["meta"] = await s.run()

        srv = await audiosocket.serve("127.0.0.1", 0, on_call)
        await _fake_asterisk(srv.sockets[0].getsockname()[1], 6.0, got)
        for _ in range(100):
            if "meta" in out:
                break
            await asyncio.sleep(0.05)
        srv.close()
        await fake.stop()
        return out["meta"], got, book

    with tempfile.TemporaryDirectory() as d:
        return asyncio.run(run(Path(d)))


def test_retry_text():
    assert is_quota(MSG) and not is_quota("internal error")
    assert retry_seconds(MSG) == 10 * 3600 + 59 * 60 + 53
    assert retry_seconds("no time") == 3600


def test_book_is_kept_on_disk():
    with tempfile.TemporaryDirectory() as d:
        b = KeyBook(Path(d) / "k.json")
        b.names = ["K1", "K2", "K3"]
        b.started("K1")
        b.refused("K2", MSG)
        c = KeyBook(Path(d) / "k.json")
        assert c.free() == ["K3", "K1"]
        assert c.bad["K2"] > time.time() + 39000


def test_call_goes_on_with_the_next_key():
    meta, got, book = _call({"K1", "K2"})
    assert meta["end_cause"] == "agent_end", meta
    assert got["bytes_in"] > 0
    assert book.free() == ["K3"]


def test_all_keys_empty_ends_the_call():
    meta, _, book = _call({"K1", "K2", "K3"})
    assert meta["end_cause"] == "no_quota", meta
    assert not book.free()
