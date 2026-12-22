"""Record an agent's fixed sentences ([clips] in the agent file) in the voice model's own voice.

Usage (WSL): python scripts/make-clips.py secretary-fa [--only greeting,warning] [--force]
Writes <agent file without .toml>/<clip>.wav (8 kHz mono, trimmed). One Live session per sentence and try.
"""
import argparse, asyncio, os, re, sys, wave
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np
from phone_agent import config as C
from phone_agent.agent import spec
from phone_agent.audio.levels import dbfs
from phone_agent.audio.resample import StreamResampler
from phone_agent.live.client import Handlers
from phone_agent.live.keys import KeyBook, is_quota, open_live
from phone_agent.runner import agent_dirs, live_cfg

PROMPT = ("This is a recording studio, not a phone call. You are a warm, polite voice actor. Your only job: right now, without "
          "waiting for anyone, read this Persian line aloud once, word for word to its very last word, in natural "
          "colloquial Persian at a lively pace, then stay silent. The line: «{}»")
bare = lambda s: re.sub(r"[^\w]", "", s.replace("\u200c", ""))


async def say(cfg, agent, book, text: str):
    rs, pcm, heard = StreamResampler(24000, 8000, low_delay=True), [], []
    s = await open_live(live_cfg(cfg, agent), book)
    s.h = Handlers(on_audio=lambda sid, b: pcm.append(rs.process(b)),
                   on_transcript=lambda src, tid, t: heard.append(t) if src != "user" else None,
                   on_error=lambda e: (print("error", s.key_id, str(e)[:200]), is_quota(e) and book.refused(s.key_id, str(e))))
    await s.create(PROMPT.format(text), [])
    book.started(s.key_id)
    for _ in range(110):                       # 11 s of silence in real time
        if s.ended.is_set():
            break
        await s.append_audio(b"\0" * 3200)
        await asyncio.sleep(0.1)
    await s.complete()
    a = np.frombuffer(b"".join(pcm), "<i2")
    loud = [i for i in range(0, len(a) - 159, 160) if dbfs(a[i:i + 160].tobytes()) > -48]
    return (a[max(0, loud[0] - 400):loud[-1] + 800] if loud else a[:0]), " ".join(heard).strip()


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("agent"); ap.add_argument("--only", default=""); ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    cfg = C.load()
    f = next(d / f"{a.agent}.toml" for d in agent_dirs(cfg) if (d / f"{a.agent}.toml").exists())
    agent, book = spec.load(f), KeyBook(C.data_dir(cfg) / "live-keys.json")
    for name, text in agent.clip_text.items():
        out = spec.clip_path(f, name)
        if (a.only and name not in a.only.split(",")) or (out.exists() and not a.force):
            continue
        for _ in range(3):
            pcm, heard = await say(cfg, agent, book, text)
            ok = pcm.size > 0 and bare(heard) == bare(text)
            print(f"{name}: {pcm.size / 8000:.1f} s, exact={ok}: {heard}", flush=True)
            if ok:
                break
        if not pcm.size:
            print(f"{name}: no audio, not written")
            continue
        out.parent.mkdir(exist_ok=True)
        with wave.open(str(out), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(pcm.tobytes())


asyncio.run(main())
