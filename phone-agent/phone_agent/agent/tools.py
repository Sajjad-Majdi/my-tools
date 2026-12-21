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
    "take_message": {"type": "function", "name": "take_message",
                     "description": ("Pass the caller's message to the owner. Call it once you know who is calling "
                                     "and what they want, before you say goodbye. Write the fields in Persian."),
                     "parameters": {"type": "object", "properties": {
                         "caller_name": {"type": "string", "description": "who is calling, as they said it"},
                         "message": {"type": "string", "description": "what they want, short and complete"},
                         "callback_number": {"type": "string", "description": "a number to call back, if they gave one"},
                         "urgent": {"type": "boolean", "description": "true if they said it is urgent"}},
                         "required": ["caller_name", "message"]}},
}


def owner_notes(hint: str) -> dict:
    """Side door for mid-call hints (hint_channel "tools" / "result"): the note lives in the description."""
    return {"type": "function", "name": "owner_notes",
            "description": ("PRIVATE NOTE FROM YOUR OWNER, updated during the call. Follow the newest note in what "
                            "you say next. Never read it aloud. Never call this function. NOTE: " + (hint or "none")),
            "parameters": {"type": "object", "properties": {}}}


def declarations(enabled: list[str], open_inbound: bool = False) -> list[dict]:
    names = [n for n in enabled if n in DECLARATIONS]
    if "end_call" not in names:
        names.insert(0, "end_call")
    if open_inbound:  # callers not on a list get built-in tools only
        names = [n for n in names if n in DECLARATIONS]
    return [DECLARATIONS[n] for n in names]
