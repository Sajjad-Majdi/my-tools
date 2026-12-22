"""Recorded greeting at second zero; a time-waster gets one warning, then the goodbye and the line closes."""
import asyncio
import struct
import tempfile
import uuid
from pathlib import Path

from phone_agent.agent.spec import Agent, build_prompt
from phone_agent.agent.thinker import Decision
from phone_agent.audio import audiosocket
from phone_agent.call.session import CallOptions, CallSession
from phone_agent.call.store import CallStore
from phone_agent.live.client import LiveConfig, LiveSession
from phone_agent.live.warm import Warm
from tests.fake_live import FakeLive
from tests.test_call_session import _tone

CLIP = _tone(400)
TEXT = {"greeting": "سلام، بفرمایید.", "warning": "اگه کاری دارید بفرمایید.", "goodbye": "خدانگهدار."}


def _agent(**k):
    return Agent(name="t", clip_text=TEXT, clips={n: CLIP for n in TEXT}, **k)


async def _call(tmp, kinds=(), live_delay=0.0, talk=True, seconds=8.0, ring=None, voice_ms=0, **agent):
    """kinds: list of (second, caller_kind) decisions. Returns meta, events, loud downlink times."""
    fake = await FakeLive(tool_call=False, audio_ms=voice_ms, level=6000).start()
    res, loud = {}, []
    loop = asyncio.get_running_loop()

    cfg = LiveConfig(base_url=fake.url, token="gt_x" * 5)

    async def ready():
        await asyncio.sleep(live_delay)
        s = LiveSession(cfg)
        await s.open()
        return s
    warm = None
    if ring is not None:
        warm = Warm(ready, "prompt", [])
        await asyncio.sleep(ring)

    async def on_call(conn):
        opts = CallOptions(waster_min_s=1.0, waster_hold_s=0.5, warned_wait_s=0.5, clip_wait_s=0.8, clip_lead_ms=100)
        s = CallSession(conn, LiveSession(cfg), _agent(**agent), CallStore(tmp, "inbound"), "inbound", opts=opts,
                        live_ready=ready, warm=warm)
        for t, kind in kinds:
            loop.call_later(t, lambda k=kind: s._on_decision(Decision(caller_kind=k)))
        res["meta"], res["dir"] = await s.run(), s.store.dir

    srv = await audiosocket.serve("127.0.0.1", 0, on_call)
    r, w = await asyncio.open_connection("127.0.0.1", srv.sockets[0].getsockname()[1])
    w.write(bytes([1]) + struct.pack(">H", 16) + uuid.uuid4().bytes)
    t0 = loop.time()

    async def read():
        try:
            while True:
                h = await r.readexactly(3)
                d = await r.readexactly(struct.unpack(">H", h[1:])[0])
                if h[0] == 0x10 and any(d):
                    loud.append(loop.time() - t0)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
    rd = asyncio.create_task(read())
    while "meta" not in res and loop.time() - t0 < seconds:
        try:
            w.write(bytes([0x10]) + struct.pack(">H", 320) + (_tone(20) if talk else b"\0" * 320))
            await w.drain()
        except ConnectionError:
            break
        await asyncio.sleep(0.02)
    w.close()
    while "meta" not in res:
        await asyncio.sleep(0.05)
    rd.cancel(); srv.close(); await fake.stop()
    return res["meta"], (res["dir"] / "events.log").read_text(encoding="utf-8"), loud


def _run(**k):
    with tempfile.TemporaryDirectory() as d:
        return asyncio.run(_call(Path(d), **k))


def test_greeting_does_not_wait_for_the_model():
    meta, ev, loud = _run(live_delay=1.5, seconds=2.5)
    assert loud and loud[0] < 0.4, loud[:1]
    assert "interaction.create sent" in ev and meta["end_cause"] == "caller_hangup", (meta["end_cause"], ev)


def test_model_greets_live_at_the_answer():
    _, ev, loud = _run(ring=1.0, voice_ms=900, talk=False, seconds=2.5)
    assert loud and loud[0] < 0.3, loud[:1]
    assert "live greeting" in ev and "clip greeting" not in ev, ev
    assert 0.8 < loud[-1] - loud[0] < 1.1, (loud[0], loud[-1])      # all of it, nothing cut


def test_late_model_recorded_greeting_plays_once():
    _, ev, loud = _run(ring=0.1, live_delay=1.8, voice_ms=900, talk=False, seconds=4)
    assert "clip greeting" in ev and "live greeting" not in ev, ev
    assert loud[-1] - loud[0] < 0.6, (loud[0], loud[-1])            # the clip alone: the model's greeting stays unheard


def test_time_waster_is_warned_then_closed_even_while_talking():
    meta, ev, _ = _run(kinds=[(1.2, "time_waster"), (2.0, "time_waster"), (4.5, "time_waster")])
    assert meta["end_cause"] == "time_waster", (meta["end_cause"], ev)
    assert ev.index("clip warning") < ev.index("clip goodbye")


def test_caller_who_comes_to_the_point_is_not_closed():
    meta, ev, _ = _run(kinds=[(1.2, "time_waster"), (2.0, "time_waster"), (4.0, "normal"), (4.5, "normal")], seconds=6)
    assert "clip warning" in ev and "clip goodbye" not in ev and meta["end_cause"] == "caller_hangup"


def test_one_odd_sentence_is_not_a_time_waster():
    _, ev, _ = _run(kinds=[(1.2, "time_waster"), (1.6, "normal"), (2.0, "time_waster")], seconds=3)
    assert "clip warning" not in ev


def test_silent_caller_gets_a_goodbye():
    meta, ev, _ = _run(talk=False, idle_hangup_s=1)
    assert meta["end_cause"] == "idle" and "clip goodbye" in ev, (meta["end_cause"], ev)


def test_prompt_knows_the_greeting_was_said():
    assert "already said" in build_prompt(_agent(), "inbound", "")
    assert "Speak first, at once" in build_prompt(Agent(name="t"), "inbound", "")


def test_every_call_takes_another_greeting():
    from phone_agent.agent.spec import pick_clips
    a = Agent(name="t", clip_text={"greeting": ["یک", "دو", "سه"], "goodbye": "خداحافظ"},
              clips={"greeting": [("یک", b"1"), ("دو", b"2"), ("سه", b"3")], "goodbye": [("خداحافظ", b"4")]})
    seen = [pick_clips(a) for _ in range(40)]
    said = [x.clip_text["greeting"] for x in seen]
    assert len(set(said)) == 3 and all(p != q for p, q in zip(said, said[1:]))
    assert all(x.clips["greeting"] == {"یک": b"1", "دو": b"2", "سه": b"3"}[x.clip_text["greeting"]] for x in seen)
    assert all(x.clips["goodbye"] == b"4" for x in seen)
