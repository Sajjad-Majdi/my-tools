"""Backchannel / interruption prompt blocks (spec 4.1 item 5).

These must be Google's exact strings from the Duplex guide, section "Tuning backchanneling and interruption
behavior" (https://ai.google.dev/gemini-api/docs/live-api/duplex). Google: use them verbatim, put them last, and
keep no other backchannel or interruption rule in the prompt.
"""
COPIED_ON = "2026-12-22"
STRINGS: dict[tuple[str, str], str] = {  # ("backchannel"|"interruption", "LOW"|"HIGH") -> exact text
    ("backchannel", "LOW"): (
        'Model backchannel frequency: LOW.\n'
        '- Do not emit mid-turn backchannels (e.g., "mm-hmm", "yeah", "right") while the user is speaking; remain completely silent until the user finishes their turn (unless explicitly asked to echo or confirm).'),
    ("backchannel", "HIGH"): (
        'Model backchannel frequency: HIGH.\n'
        '- Actively emit ultra-brief (1-3 words, <= 800ms), context-relevant verbal backchannels (e.g., "mm-hmm", "yeah", "got it", "oh nice") at natural clause boundaries while the user is speaking without spilling over into multi-word sentences or hijacking the floor.'),
    ("interruption", "LOW"): (
        'Model interruption frequency: LOW.\n'
        '- Never interrupt the user mid-turn, finish their sentences, or chime in during pauses or stalls—even if they state a factual error, planning contradiction, or safety hazard. Always wait until the user completely finishes their turn before responding (unless the user explicitly instructs you to interrupt or count down together).'),
    ("interruption", "HIGH"): (
        'Model interruption frequency: HIGH.\n'
        '- Engage as an active, collaborative partner while the user is speaking: proactively chime in to flag factual, math, scheduling, or safety issues early, help finish a stalled word, offer brief encouragement, or join countdowns and unison phrases.'),
}


def block(backchannel: str, interruption: str) -> str:
    out = []
    for kind, level in (("backchannel", backchannel), ("interruption", interruption)):
        if level:
            text = STRINGS.get((kind, level.upper()))
            if not text:
                raise ValueError(f"{kind}={level} needs Google's verbatim string in agent/knobs.py")
            out.append(text)
    return "\n\n".join(out)
