"""Streaming resamplers (spec 3.3, 3.4). soxr when installed, else a stateful polyphase FIR (scipy)."""
from __future__ import annotations

from math import gcd

import numpy as np

try:
    import soxr  # type: ignore
except ImportError:  # pragma: no cover - depends on the machine
    soxr = None


class _FirStream:
    def __init__(self, src: int, dst: int):
        from scipy.signal import firwin
        g = gcd(src, dst)
        self.up, self.down = dst // g, src // g
        cutoff = 0.95 / max(self.up, self.down)
        self.h = (firwin(24 * max(self.up, self.down) + 1, cutoff) * self.up).astype(np.float64)
        self.zi = np.zeros(len(self.h) - 1)
        self.phase = 0  # index of the next kept sample in the upsampled stream

    def process(self, x: np.ndarray) -> np.ndarray:
        from scipy.signal import lfilter
        if x.size == 0:
            return np.zeros(0, dtype=np.float64)
        u = np.zeros(x.size * self.up)
        u[::self.up] = x
        y, self.zi = lfilter(self.h, 1.0, u, zi=self.zi)
        out = y[self.phase::self.down]
        self.phase = (self.phase - len(y)) % self.down
        return out


class StreamResampler:
    """PCM16 bytes in, PCM16 bytes out, one instance per call and direction."""

    def __init__(self, src_rate: int, dst_rate: int, low_delay: bool = True):
        # low_delay: our FIR (1.5 ms delay, -58 dB images; inaudible on G.711) instead of soxr HQ (21-66 ms delay).
        self.src, self.dst = src_rate, dst_rate
        if soxr is not None and not low_delay:
            self._s = soxr.ResampleStream(src_rate, dst_rate, 1, dtype="float32", quality="HQ")
            self._fir = None
        else:
            self._s = None
            self._fir = _FirStream(src_rate, dst_rate)

    def process(self, pcm: bytes) -> bytes:
        x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        if self._s is not None:
            y = self._s.resample_chunk(x)
        else:
            y = self._fir.process(x.astype(np.float64))
        return (np.clip(y, -1.0, 0.99997) * 32768.0).astype("<i2").tobytes()
