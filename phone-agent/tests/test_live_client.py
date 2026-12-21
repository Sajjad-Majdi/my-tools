import asyncio

from phone_agent.live.client import Handlers, LiveConfig, LiveSession
from tests.fake_live import FakeLive


def test_full_session_against_fake_server():
    async def run():
        fake = await FakeLive().start()
        got = {"audio": 0, "starts": [], "stops": [], "texts": [], "tools": []}

        async def tool(cid, name, args):
            got["tools"].append((cid, name, args))
            return {"ok": True}

        h = Handlers(on_audio_start=lambda s: got["starts"].append(s),
                     on_audio=lambda s, b: got.__setitem__("audio", got["audio"] + len(b)),
                     on_audio_stop=lambda s: got["stops"].append(s),
                     on_transcript=lambda src, tid, text: got["texts"].append((src, text)),
                     on_function_call=tool)
        s = LiveSession(LiveConfig(base_url=fake.url, token="gt_test_token_123456"), h)
        await s.open()
        await s.create("prompt", [{"type": "function", "name": "end_call"}])
        await asyncio.wait_for(s.created.wait(), 2)
        for _ in range(10):
            await s.append_audio(b"\x00\x00" * 1600)  # 100 ms at 16 kHz
        await asyncio.sleep(0.3)
        await s.complete()
        await fake.stop()
        return s, fake, got

    s, fake, got = asyncio.run(run())
    assert s.interaction_id == "int-1"
    assert got["starts"] == ["s1"] and got["stops"] == ["s1"]
    assert got["audio"] == 2 * 24 * 600
    assert got["texts"] == [("model", "سلام")]          # interim ignored
    assert got["tools"] == [("c1", "end_call", {"reason": "done"})]
    results = [e for e in fake.received if e["event_type"] == "function_result"]
    assert results and results[0]["call_id"] == "c1" and results[0]["is_error"] is False
    assert fake.audio_bytes_in == 10 * 3200
    create = fake.received[0]
    assert create["model"] == "gemini-live-duplex-1" and create["store"] is False
    assert create["generation_config"]["audio_config"]["input_stream"] == "audio/pcm;rate=16000"
    assert fake.headers[0]["x-goog-api-key"] == "gt_test_token_123456"
    assert any(e["event_type"] == "interaction.complete" for e in fake.received)
    assert not any(e["event_type"] == "input.audio.stop" for e in fake.received)
    assert s.usage.get("total_audio_seconds") == 2.0
