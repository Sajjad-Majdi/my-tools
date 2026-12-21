"""Thought pages must wait for the end of the caller's turn."""
from types import SimpleNamespace

from phone_agent.audio.levels import SpeechMeter
from phone_agent.call.session import CallOptions, CallSession


def _session(last_speech: float, sentence_open: bool) -> CallSession:
    s = object.__new__(CallSession)
    s.opts, s.caller_meter = CallOptions(), SpeechMeter()
    s.caller_meter.last_speech_t = last_speech
    s._caller_open, s.thinker = sentence_open, None
    s.store = SimpleNamespace(ms=lambda: 0, transcript=lambda *a: None)
    s._tr_start, s._farewell_t, s._caller_bye = {}, None, False
    return s


def test_no_page_in_a_short_pause():
    assert not _session(10.0, False)._caller_done(10.5)


def test_page_after_a_finished_sentence():
    assert _session(10.0, False)._caller_done(10.9)


def test_open_sentence_waits_longer():
    s = _session(10.0, True)
    assert not s._caller_done(11.5)
    assert s._caller_done(12.6)


def test_transcript_opens_and_closes_the_turn():
    s = _session(10.0, False)
    s._on_transcript_delta("user", "t1", "سلام")
    assert s._caller_open
    s._on_transcript("user", "t1", "سلام، خوبی؟")
    assert not s._caller_open
    s._on_transcript_delta("model", "t2", "بله")
    assert not s._caller_open
