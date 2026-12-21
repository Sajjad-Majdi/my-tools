"""Stereo call recorder (spec 3.8): left = the other person, right = the agent as sent to Asterisk. 8 kHz PCM16."""
from __future__ import annotations

import wave
from pathlib import Path

import numpy as np


class Recorder:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.w = wave.open(str(path), "wb")
        self.w.setnchannels(2)
        self.w.setsampwidth(2)
        self.w.setframerate(8000)
        self.frames = 0

    def write(self, caller: bytes, agent: bytes) -> None:
        a = np.frombuffer(caller, dtype="<i2")
        b = np.frombuffer(agent, dtype="<i2")
        n = min(a.size, b.size)
        st = np.empty(n * 2, dtype="<i2")
        st[0::2], st[1::2] = a[:n], b[:n]
        self.w.writeframes(st.tobytes())
        self.frames += n

    def close(self) -> None:
        try:
            self.w.close()
        except Exception:
            pass
