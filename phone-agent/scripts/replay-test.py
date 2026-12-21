"""Replay the caller side of a recorded call into fresh Live sessions (no phone line) and count how often the agent
starts to talk while the caller is talking. Compares variants of the prompt and page timing side by side.

Usage (WSL): python scripts/replay-test.py <call folder> [--reps 2] [--variants old,pages,new]
  old   = pages at the first 0.3 s of silence, no backchannel/interruption setting (behaviour until 2026-12-21)
  pages = pages wait for the end of the caller's turn, no setting
  new   = pages wait + backchannel LOW + interruption LOW
Every replay uses one real session of the daily limit (5 per key on the free tier): keep --reps small.
The caller audio is a fixed recording, so he does not react to the agent: compare variants, not absolute numbers.
"""
import argparse, asyncio, dataclasses, json, os, struct, sys, tempfile, uuid, wave
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from pathlib import Path
import numpy as np
from phone_agent import config as C
from phone_agent.agent import spec
from phone_agent.audio import audiosocket
from phone_agent.audio.levels import dbfs
from phone_agent.call.session import CallSession
from phone_agent.call.store import CallStore
from phone_agent.live.client import LiveSession
from phone_agent.runner import agent_dirs, call_opts, live_cfg, make_thinker


def spans(pcm: np.ndarray, th: float, join: float = 0.5, least: float = 0.12):
    """(start, end) seconds of speech: 20 ms frames above th, gaps under `join` s closed, blips dropped."""
    out = []
    for i in range(0, len(pcm) - 159, 160):
        if dbfs(pcm[i:i + 160].tobytes()) > th:
            t = i / 8000
            if out and t - out[-1][1] < join:
                out[-1][1] = t + 0.02
            else:
                out.append([t, t + 0.02])
    return [s for s in out if s[1] - s[0] >= least]


async def one(cfg, variant: str, rep: int, caller: bytes, root: Path) -> dict:
    agent = dataclasses.replace(spec.find("secretary-fa", agent_dirs(cfg)))
    if variant != "new":
        agent.backchannel = agent.interruption = ""
    opts = call_opts(cfg, None)
    if variant == "old":
        opts.page_quiet_s = opts.page_open_max_s = 0.3
    done: asyncio.Future = asyncio.get_running_loop().create_future()

    async def on_call(conn):
        try:
            live = LiveSession(live_cfg(cfg, agent)); await asyncio.wait_for(live.open(), 10)
            store = CallStore(root / f"{variant}{rep}", "inbound")
            s = CallSession(conn, live, agent, store, "inbound", "", "", opts)
            s.thinker = make_thinker(cfg, agent, "inbound", "", store, s._on_decision)
            meta = await s.run()
            done.set_result((store.dir, meta))
        except Exception as e:
            done.set_exception(e)

    srv = await audiosocket.serve("127.0.0.1", 0, on_call)
    r, w = await asyncio.open_connection("127.0.0.1", srv.sockets[0].getsockname()[1])
    w.write(bytes([1]) + struct.pack(">H", 16) + uuid.uuid4().bytes)

    async def drain():
        while await r.read(4096):
            pass
    dr, loop = asyncio.create_task(drain()), asyncio.get_running_loop()
    t0 = loop.time()
    for i in range(0, len(caller), 320):
        if done.done():
            break
        try:
            w.write(bytes([0x10]) + struct.pack(">H", 320) + caller[i:i + 320].ljust(320, b"\0")); await w.drain()
        except ConnectionError:
            break
        await asyncio.sleep(max(0.0, t0 + (i // 320 + 1) * 0.02 - loop.time()))
    w.close()
    folder, meta = await asyncio.wait_for(done, 25)
    dr.cancel(); srv.close()
    with wave.open(str(folder / "audio.wav"), "rb") as f:
        a = np.frombuffer(f.readframes(f.getnframes()), "<i2").reshape(-1, 2)
    him, her = spans(a[:, 0], -45), spans(a[:, 1], -50)
    cut = [round(s, 1) for s, e in her if any(cs + 0.1 < s < ce - 0.2 for cs, ce in him)]
    over = sum(max(0.0, min(e, ce) - max(s, cs)) for s, e in her for cs, ce in him)
    ev = (folder / "events.log").read_text(encoding="utf-8").splitlines()
    log = [x.strip()[:200] for x in ev if any(k in x for k in ("thinker", "hint", "error", "failed", "closed"))]
    rows = [json.loads(x) for x in (folder / "transcript.jsonl").read_text(encoding="utf-8").splitlines()]
    return {"variant": variant, "rep": rep, "cut_ins": len(cut), "at_s": cut, "agent_turns": len(her),
            "overlap_s": round(over, 1), "agent_s": round(sum(e - s for s, e in her), 1), "end": meta.get("end_cause"),
            "secs": round(len(a) / 8000), "pages": len(list(folder.glob("thought_*.jpg"))),
            "log": log, "said": [x["text"] for x in rows if x["role"] == "agent"]}


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("call"); ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--variants", default="old,pages,new")
    ap.add_argument("--log", action="store_true", help="also print the thinker, page and error events")
    a = ap.parse_args()
    with wave.open(str(Path(a.call) / "audio.wav"), "rb") as f:
        caller = np.frombuffer(f.readframes(f.getnframes()), "<i2").reshape(-1, 2)[:, 0].tobytes()
    cfg = C.load()
    with tempfile.TemporaryDirectory() as d:
        res = await asyncio.gather(*[one(cfg, v, n, caller, Path(d)) for v in a.variants.split(",")
                                     for n in range(a.reps)], return_exceptions=True)
    for x in res:
        if isinstance(x, dict) and not a.log and x["end"] != "error":
            x.pop("log")
        print(json.dumps(x, ensure_ascii=False) if isinstance(x, dict) else f"FAILED {type(x).__name__}: {x}")


asyncio.run(main())
