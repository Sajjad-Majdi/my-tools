"""Level meter (spec 3.7). Used for the yield test, idle timer and latency figures. Never for gating."""
from __future__ import annotations

import math

import numpy as np


def dbfs(frame: bytes) -> float:
    if not frame:
        return -120.0
    a = np.frombuffer(frame, dtype="<i2").astype(np.float32)
    rms = math.sqrt(float(np.mean(a * a))) if a.size else 0.0
    return 20 * math.log10(rms / 32768.0) if rms > 0 else -120.0


class SpeechMeter:
    """'speech' = above threshold for at least min_ms (frames are 20 ms)."""

    def __init__(self, threshold_db: float = -45.0, min_ms: int = 60, frame_ms: int = 20):
        self.th, self.need, self.fms = threshold_db, max(1, min_ms // frame_ms), frame_ms
        self.run = 0
        self.speaking = False
        self.last_speech_t = -1e9  # seconds, set by caller clock

    def feed(self, frame: bytes, t: float) -> bool:
        if dbfs(frame) > self.th:
            self.run += 1
        else:
            self.run = 0
        self.speaking = self.run >= self.need
        if self.speaking:
            self.last_speech_t = t
        return self.speaking

    def spoke_within(self, t: float, seconds: float) -> bool:
        return t - self.last_speech_t <= seconds
