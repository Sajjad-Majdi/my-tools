"""S4 measurement, no phone line (spec 3.4): stream a WAV to the model in real time and log every server event.

Writes data/live-probe/<time>.jsonl (arrival time, type, stream_id, audio ms) and <time>_model.wav (24 kHz).
Report: lead per stream, whether stop/start mark utterances, events around a scripted interruption.
"""
from __future__ import annotations

import asyncio
import base64
import json
import time
import wave
from datetime import datetime
from pathlib import Path

import numpy as np

from .client import Handlers, LiveConfig, LiveSession
from ..audio.resample import StreamResampler


def _read_wav_16k(path: Path) -> bytes:
    with wave.open(str(path), "rb") as w:
        rate, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if sw != 2:
        raise ValueError("WAV must be 16-bit PCM")
    a = np.frombuffer(raw, dtype="<i2")
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1).astype("<i2")
    pcm = a.tobytes()
    return pcm if rate == 16000 else StreamResampler(rate, 16000).process(pcm)


async def run(cfg: LiveConfig, prompt: str, wav: Path, out_dir: Path, tail_s: float = 8.0) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path, model_wav = out_dir / f"{stamp}.jsonl", out_dir / f"{stamp}_model.wav"
    f = open(log_path, "w", encoding="utf-8")
    mw = wave.open(str(model_wav), "wb")
    mw.setnchannels(1); mw.setsampwidth(2); mw.setframerate(24000)
    t0 = time.monotonic()
    streams: dict[str, dict] = {}

    def rec(kind: str, **kw):
        f.write(json.dumps({"t_ms": int((time.monotonic() - t0) * 1000), "type": kind, **kw}, ensure_ascii=False) + "\n")
        f.flush()

    def on_audio(sid, pcm):
        st = streams.setdefault(sid, {"first": time.monotonic(), "audio_s": 0.0})
        st["audio_s"] += len(pcm) / 2 / 24000
        lead = st["audio_s"] - (time.monotonic() - st["first"])
        mw.writeframes(pcm)
        rec("output.audio.append", stream_id=sid, audio_ms=int(len(pcm) / 48), lead_ms=int(lead * 1000))

    h = Handlers(on_created=lambda i: rec("interaction.created", id=i),
                 on_audio_start=lambda s: rec("output.audio.start", stream_id=s),
                 on_audio=on_audio, on_audio_stop=lambda s: rec("output.audio.stop", stream_id=s),
                 on_transcript=lambda src, tid, text: rec("transcript", source=src, text=text),
                 on_status=lambda ev: rec("status", **{k: v for k, v in ev.items() if k != "event_type"}),
                 on_error=lambda e: rec("error", error=e),
                 on_end=lambda t, ev: rec(t),
                 on_raw=lambda ev: rec("raw", event=ev))
    s = LiveSession(cfg, h)
    await s.open()
    rec("socket.open", key=s.key_id)
    await s.create(prompt, [])
    # Duplex advances on an unbroken audio stream: start streaming at once, do not wait for interaction.created.
    pcm = _read_wav_16k(wav)
    chunk = 3200  # 100 ms
    silence = b"\x00" * chunk
    rec("input.start", seconds=round(len(pcm) / 32000, 2))
    nxt = time.monotonic()
    i = 0
    end = len(pcm) + int(tail_s * 32000)
    while i < end and not s.ended.is_set():
        await s.append_audio(pcm[i:i + chunk] if i < len(pcm) else silence)
        i += chunk
        nxt += 0.1
        await asyncio.sleep(max(0.0, nxt - time.monotonic()))
    rec("input.end", created=s.created.is_set(), reason=getattr(s, "close_reason", ""))
    await s.complete()
    rec("usage", **s.usage)
    f.close(); mw.close()
    return log_path
