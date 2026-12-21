"""Tell the owner about a call through a Telegram bot (config [notify]).

[notify]
telegram_token_env = "PA_TG_TOKEN"        # env var holding the bot token
telegram_api_root_env = "PA_TG_API_ROOT"  # optional env var: a relay root instead of https://api.telegram.org
telegram_chat_id = "123456"

A message that cannot be sent is kept in data/notify-pending.jsonl and sent with the next one.
"""
from __future__ import annotations

import html
import json
import logging
import os
import socket
import time
import urllib.request
from pathlib import Path

from . import config as C

log = logging.getLogger("phone_agent.notify")

# WSL mirrored networking: IPv6 connects can hang until timeout. Prefer IPv4 for these plain HTTPS calls.
_orig_getaddrinfo = socket.getaddrinfo


def _ipv4_first(*a, **k):
    res = _orig_getaddrinfo(*a, **k)
    v4 = [r for r in res if r[0] == socket.AF_INET]
    return v4 or res


socket.getaddrinfo = _ipv4_first


def _send(cfg: dict, text: str) -> bool:
    n = cfg.get("notify", {})
    token = os.environ.get(n.get("telegram_token_env", ""), "").strip()
    chat = str(n.get("telegram_chat_id", "")).strip()
    if not token or not chat:
        log.warning("notify: no Telegram token or chat id configured")
        return False
    root = (os.environ.get(n.get("telegram_api_root_env", ""), "") or "https://api.telegram.org").strip().rstrip("/")
    body = json.dumps({"chat_id": chat, "text": text, "parse_mode": "HTML",
                       "disable_web_page_preview": True}).encode()
    req = urllib.request.Request(f"{root}/bot{token}/sendMessage", body,
                                 headers={"Content-Type": "application/json", "User-Agent": "phone-agent/1.0"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for attempt in range(3):
        try:
            with opener.open(req, timeout=20) as r:
                if json.load(r).get("ok"):
                    return True
        except Exception as e:
            log.warning("notify attempt %d failed: %s", attempt + 1, type(e).__name__)
        time.sleep(2 * (attempt + 1))
    return False


def send(cfg: dict, text: str) -> bool:
    pending = C.data_dir(cfg) / "notify-pending.jsonl"
    queue = []
    if pending.exists():
        queue = [json.loads(l)["text"] for l in pending.read_text(encoding="utf-8").splitlines() if l.strip()]
    queue.append(text)
    left = [t for t in queue if not _send(cfg, t)]
    if left:
        pending.write_text("".join(json.dumps({"text": t}, ensure_ascii=False) + "\n" for t in left), encoding="utf-8")
    elif pending.exists():
        pending.unlink()
    return not left


SUMMARY_PROMPT = (
    "Below is the transcript of a phone call that a secretary answered for its owner. Return JSON with: "
    "caller_name (who called, as they said it, or empty), message (what they want from the owner, one or two "
    "short Persian sentences, or empty if nothing), callback_number (only if they gave one), urgent (true/false). "
    "Use only what the caller said.\n\n")


def summarize(cfg: dict, folder: Path) -> dict | None:
    """Who called and what they want, from transcript.jsonl, by a text model (config notify.summary_model)."""
    model = C.get(cfg, "notify.summary_model", "")
    token = C.env_value(cfg, "live.token_env") or ""
    p = folder / "transcript.jsonl"
    if not model or not token or not p.exists():
        return None
    lines = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        lines.append(f"{'caller' if r.get('role') == 'caller' else 'secretary'}: {r.get('text', '')}")
    if not any(l.startswith("caller:") for l in lines):
        return None
    base = C.get(cfg, "live.base_url").replace("wss://", "https://").replace("ws://", "http://").rstrip("/")
    body = json.dumps({"contents": [{"role": "user", "parts": [{"text": SUMMARY_PROMPT + "\n".join(lines)}]}],
                       "generationConfig": {"responseMimeType": "application/json", "temperature": 0}}).encode()
    req = urllib.request.Request(f"{base}/v1beta/models/{model}:generateContent", body,
                                 headers={"Content-Type": "application/json", "User-Agent": "phone-agent/1.0",
                                          C.get(cfg, "live.auth_header", "x-goog-api-key"): token})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=40) as r:
            d = json.load(r)
        out = json.loads(d["candidates"][0]["content"]["parts"][0]["text"])
        if isinstance(out, list):
            out = out[0] if out else {}
        return {k: out.get(k) for k in ("caller_name", "message", "callback_number", "urgent")} if out else None
    except Exception as e:
        log.warning("summary failed: %s", type(e).__name__)
        return None


def _caller_lines(folder: Path, limit: int = 8) -> list[str]:
    p = folder / "transcript.jsonl"
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("role") == "caller" and (r.get("text") or "").strip():
            out.append(r["text"].strip())
    return out[-limit:]


def inbound_text(caller: str, meta: dict, folder: Path) -> str:
    e = html.escape
    lines = ["<b>تماس با خط خونه:</b>", f"شماره: {e(caller or 'نامشخص')}",
             f"ساعت: {time.strftime('%H:%M')} · مدت: {int(meta.get('seconds') or 0)} ثانیه"]
    msgs = meta.get("messages") or []
    for m in msgs:
        lines.append("")
        if m.get("urgent"):
            lines.append("<b>فوری</b>")
        lines.append(f"<b>کی:</b> {e(str(m.get('caller_name') or '-'))}")
        lines.append(f"<b>کار:</b> {e(str(m.get('message') or '-'))}")
        if m.get("callback_number"):
            lines.append(f"<b>شماره‌ی تماس:</b> {e(str(m['callback_number']))}")
    if not msgs:
        said = _caller_lines(folder)
        lines.append("")
        lines.append("پیغامی ثبت نکرد." + (" حرف‌هاش:" if said else ""))
        lines += [f"- {e(s)}" for s in said]
    if meta.get("end_cause") == "no_quota":
        lines.append("")
        lines.append("(سهمیه‌ی امروز مدل صوتی تموم شده بود و منشی نتونست حرف بزنه.)")
    if meta.get("end_cause") in ("error", "live_failed"):
        lines.append("")
        lines.append(f"(تماس با خطا تموم شد: {e(str(meta.get('end_cause')))})")
    return "\n".join(lines)
