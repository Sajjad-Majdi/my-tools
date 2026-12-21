import asyncio
import json
import struct
import tempfile
import uuid
from pathlib import Path

import numpy as np

from phone_agent.agent.spec import Agent
from phone_agent.audio import audiosocket
from phone_agent.call.session import CallOptions, CallSession
from phone_agent.call.store import CallStore
from phone_agent.live.client import LiveConfig, LiveSession
from tests.fake_live import FakeLive


def _tone(ms: int, amp: int = 6000) -> bytes:
    t = np.arange(8 * ms) / 8000
    return (amp * np.sin(2 * np.pi * 440 * t)).astype("<i2").tobytes()


async def _fake_asterisk(port: int, seconds: float, got: dict):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(bytes([0x01]) + struct.pack(">H", 16) + uuid.uuid4().bytes)
    audio = _tone(int(seconds * 1000))

    async def reader():
        try:
            while True:
                head = await r.readexactly(3)
                ln = struct.unpack(">H", head[1:])[0]
                data = await r.readexactly(ln) if ln else b""
                if head[0] == 0x10:
                    got["frames_in"] += 1
                    got["bytes_in"] += len(data)
                elif head[0] == 0x00:
                    got["hangup_from_bridge"] = True
                    return
        except (asyncio.IncompleteReadError, ConnectionError):
            return

    rt = asyncio.create_task(reader())
    for i in range(0, len(audio), 320):
        w.write(bytes([0x10]) + struct.pack(">H", 320) + audio[i:i + 320])
        await w.drain()
        await asyncio.sleep(0.02)
        if rt.done():
            break
    await asyncio.wait_for(rt, 15)
    w.close()


def test_call_ends_by_end_call_tool():
    async def run(tmp: Path):
        fake = await FakeLive(tool_call=True, audio_ms=600).start()
        result = {}
        got = {"frames_in": 0, "bytes_in": 0, "hangup_from_bridge": False}

        async def on_call(conn):
            live = LiveSession(LiveConfig(base_url=fake.url, token="gt_x" * 5))
            await live.open()
            sess = CallSession(conn, live, Agent(name="t", idle_hangup_s=30), CallStore(tmp, "outbound"),
                               "outbound", other="09120000000", task="test", opts=CallOptions())
            result["meta"] = await sess.run()
            result["dir"] = sess.store.dir

        srv = await audiosocket.serve("127.0.0.1", 0, on_call)
        port = srv.sockets[0].getsockname()[1]
        await _fake_asterisk(port, 6.0, got)
        for _ in range(100):
            if "meta" in result:
                break
            await asyncio.sleep(0.05)
        srv.close()
        await fake.stop()
        return result, got, fake

    with tempfile.TemporaryDirectory() as d:
        result, got, fake = asyncio.run(run(Path(d)))
        meta = result["meta"]
        assert meta["end_cause"] == "agent_end", meta
        assert got["hangup_from_bridge"] is True
        assert got["frames_in"] > 20 and got["bytes_in"] == got["frames_in"] * 320
        assert meta["uplink_chunks"] >= 5
        assert fake.audio_bytes_in == meta["uplink_chunks"] * 3200      # 100 ms of 16 kHz per chunk
        assert any(e["event_type"] == "interaction.complete" for e in fake.received)
        assert not any(e["event_type"] == "input.audio.stop" for e in fake.received)
        folder = result["dir"]
        call = json.loads((folder / "call.json").read_text(encoding="utf-8"))
        assert call["model"] == "gemini-live-duplex-1"
        assert (folder / "audio.wav").stat().st_size > 44
        rows = [json.loads(x) for x in (folder / "transcript.jsonl").read_text(encoding="utf-8").splitlines()]
        assert rows and rows[0]["role"] == "agent" and rows[0]["text"] == "سلام"


def test_idle_hangup():
    async def run(tmp: Path):
        fake = await FakeLive(tool_call=False, audio_ms=0).start()
        result = {}

        async def on_call(conn):
            live = LiveSession(LiveConfig(base_url=fake.url, token="gt_x" * 5))
            await live.open()
            sess = CallSession(conn, live, Agent(name="t", idle_hangup_s=1), CallStore(tmp, "inbound"), "inbound")
            result["meta"] = await sess.run()

        srv = await audiosocket.serve("127.0.0.1", 0, on_call)
        port = srv.sockets[0].getsockname()[1]
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(bytes([0x01]) + struct.pack(">H", 16) + uuid.uuid4().bytes)
        await w.drain()
        for _ in range(100):
            if "meta" in result:
                break
            await asyncio.sleep(0.05)
        w.close()
        srv.close()
        await fake.stop()
        return result

    with tempfile.TemporaryDirectory() as d:
        meta = asyncio.run(run(Path(d)))["meta"]
        assert meta["end_cause"] == "idle", meta
