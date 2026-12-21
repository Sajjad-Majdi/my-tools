import numpy as np

from phone_agent.audio.levels import SpeechMeter, dbfs
from phone_agent.audio.playout import SILENCE, Playout
from phone_agent.audio.resample import StreamResampler


def _pcm(ms, rate=8000, amp=8000):
    t = np.arange(rate * ms // 1000) / rate
    return (amp * np.sin(2 * np.pi * 300 * t)).astype("<i2").tobytes()


def test_playout_one_frame_per_pop_and_silence():
    p = Playout()
    assert p.pop() == SILENCE
    p.push("a", _pcm(100))
    assert p.depth_ms() == 100
    frames = [p.pop() for _ in range(5)]
    assert all(len(f) == 320 for f in frames) and p.pop() == SILENCE


def test_yield_flush_only_when_caller_spoke():
    p = Playout(policy="fifo_yield")
    p.push("a", _pcm(2000))
    p.pop()
    p.server_boundary("a", caller_spoke_recently=False)
    assert p.depth_ms() == 1980 and p.yield_flushes == 0          # normal sentence end: play to the end
    p.server_boundary("a", caller_spoke_recently=True)
    assert p.depth_ms() == 60 and p.yield_flushes == 1             # caller cut in: keep 60 ms with fade


def test_trim_policy_bounds_queue():
    p = Playout(policy="trim", target_ms=250, max_ms=450)
    p.push("a", _pcm(1000))
    assert p.depth_ms() <= 450 and p.trims >= 1


def test_hard_max():
    p = Playout(policy="fifo_yield", hard_max_ms=1000)
    p.push("a", _pcm(1200))
    assert 200 <= p.depth_ms() <= 250


def test_resample_lengths():
    up = StreamResampler(8000, 16000)
    down = StreamResampler(24000, 8000)
    total_up = sum(len(up.process(_pcm(100))) for _ in range(20))
    total_down = sum(len(down.process(_pcm(100, rate=24000))) for _ in range(20))
    assert abs(total_up - 2 * 16000 * 2) <= 2 * 64       # 2 s at 16 kHz, small filter delay allowed
    assert abs(total_down - 2 * 8000 * 2) <= 2 * 64


def test_levels():
    assert dbfs(SILENCE) == -120.0
    m = SpeechMeter()
    t = 0.0
    for _ in range(3):
        t += 0.02
        m.feed(_pcm(20), t)
    assert m.speaking and m.spoke_within(t, 0.1)
