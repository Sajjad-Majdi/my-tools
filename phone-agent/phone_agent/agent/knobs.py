"""Backchannel / interruption prompt blocks (spec 4.1 item 5).

These must be Google's exact strings from the Duplex guide, section "Tuning backchanneling and interruption
behavior". They have NOT been copied yet, so v1 uses the model's default behaviour (agents keep both empty).
Fill STRINGS with the verbatim text and the copy date before using LOW/HIGH.
"""
COPIED_ON = ""
STRINGS: dict[tuple[str, str], str] = {}  # ("backchannel"|"interruption", "LOW"|"HIGH") -> exact text


def block(backchannel: str, interruption: str) -> str:
    out = []
    for kind, level in (("backchannel", backchannel), ("interruption", interruption)):
        if level:
            text = STRINGS.get((kind, level.upper()))
            if not text:
                raise ValueError(f"{kind}={level} needs Google's verbatim string in agent/knobs.py")
            out.append(text)
    return "\n\n".join(out)
