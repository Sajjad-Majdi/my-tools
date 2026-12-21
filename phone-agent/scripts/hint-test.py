"""Test which side door steers gemini-live-duplex-1 mid-call (no phone line; one Live session per channel).

The caller asks for a tracking code at 8 s and again at ~22 s. The model knows no code; at --hint-at seconds the
code arrives through one channel. Pass = the first answer has no code, the second answer has it, no error.
Usage (WSL): python scripts/hint-test.py data/hint-test/question.wav tools|result|video [--hint-at 14]
"""
import argparse, asyncio, json, os, sys, time, wave
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from phone_agent import config as C
from phone_agent.agent import tools as agent_tools
from phone_agent.agent.spec import HEADER_FA, HINT_TEXT
from phone_agent.live.client import Handlers, LiveSession
from phone_agent.runner import live_cfg

HINT = "The caller's tracking code is 7421. Tell them when they ask."
CODE_MARKS = ("7421", "۷۴۲۱", "هفت", "چهار هزار", "هفتاد و چهار")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("wav"); ap.add_argument("channel", choices=("tools", "result", "video"))
    ap.add_argument("--hint-at", type=float, default=14.0)
    a = ap.parse_args()
    cfg = C.load()
    with wave.open(a.wav, "rb") as w:
        pcm = w.readframes(w.getnframes())
    rows, events, t0 = [], [], [0.0]
    el = lambda: round(time.monotonic() - t0[0], 2)
    h = Handlers(on_transcript=lambda src, tid, text: rows.append((el(), "caller" if src == "user" else "agent", text)),
                 on_error=lambda e: events.append((el(), "error", str(e)[:200])),
                 on_end=lambda t, ev: events.append((el(), t, "")))
    s = LiveSession(live_cfg(cfg))
    s.h = h
    await s.open()
    tools = [agent_tools.owner_notes("")] if a.channel in ("tools", "result") else []
    prompt = (HEADER_FA + " You are a support assistant. You do not know any tracking code unless a private note "
              "from your owner gives it. " + HINT_TEXT[a.channel])
    await s.create(prompt, tools)
    t0[0] = time.monotonic()
    chunk, sent_hint = 3200, False
    for i in range(0, len(pcm), chunk):
        if not sent_hint and el() >= a.hint_at:
            sent_hint = True
            try:
                if a.channel == "tools":
                    await s.update_tools([agent_tools.owner_notes(HINT)])
                elif a.channel == "result":
                    await s.function_result("note-1", "owner_notes", {"note": HINT})
                else:
                    from phone_agent.agent.notepad import render_jpeg
                    jpg = render_jpeg(HINT)
                    for _ in range(3):
                        await s.send_video_frame(jpg)
                events.append((el(), "hint sent", a.channel))
            except Exception as e:
                events.append((el(), "hint send failed", str(e)[:200]))
        await s.append_audio(pcm[i:i + chunk])
        await asyncio.sleep(max(0.0, t0[0] + (i // chunk + 1) * 0.1 - time.monotonic()))   # real time
    await s.complete()
    first = " ".join(t for ts, r, t in rows if r == "agent" and ts < a.hint_at)
    second = " ".join(t for ts, r, t in rows if r == "agent" and ts >= a.hint_at)
    has = lambda x: any(m in x for m in CODE_MARKS)
    verdict = "PASS" if (not has(first) and has(second) and not any(e[1] == "error" for e in events)) else "FAIL"
    out = {"channel": a.channel, "verdict": verdict, "first_answer_has_code": has(first),
           "second_answer_has_code": has(second), "rows": rows, "events": events,
           "close_reason": getattr(s, "close_reason", "")}
    os.makedirs("data/hint-test", exist_ok=True)
    with open(f"data/hint-test/{a.channel}.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: out[k] for k in ("channel", "verdict", "first_answer_has_code", "second_answer_has_code")}))
    for r in rows:
        print(r)
    for e in events:
        print(e)


asyncio.run(main())
