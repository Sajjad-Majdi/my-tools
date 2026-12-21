"""Built-in tools (spec 4.1) in the flat format of the Live Interactions API."""
from __future__ import annotations

DECLARATIONS = {
    "end_call": {"type": "function", "name": "end_call",
                 "description": "Hang up the phone call. Call it after you said goodbye.",
                 "parameters": {"type": "object", "properties": {"reason": {"type": "string"}}}},
    "send_dtmf": {"type": "function", "name": "send_dtmf",
                  "description": "Press phone keys (digits 0-9, * and #), for example to choose a menu option.",
                  "parameters": {"type": "object", "properties": {"digits": {"type": "string"}},
                                 "required": ["digits"]}},
    "save_note": {"type": "function", "name": "save_note",
                  "description": "Save a short note for the owner (a message, a time, a number).",
                  "parameters": {"type": "object", "properties": {"text": {"type": "string"}},
                                 "required": ["text"]}},
}


def declarations(enabled: list[str], open_inbound: bool = False) -> list[dict]:
    names = [n for n in enabled if n in DECLARATIONS]
    if "end_call" not in names:
        names.insert(0, "end_call")
    if open_inbound:  # callers not on a list get built-in tools only
        names = [n for n in names if n in DECLARATIONS]
    return [DECLARATIONS[n] for n in names]
