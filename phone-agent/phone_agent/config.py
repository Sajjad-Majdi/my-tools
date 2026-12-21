"""Config loading (local/config.toml over defaults) and secret redaction.

Env var NAMES are config keys; values are read only through env_value().
"""
from __future__ import annotations

import copy
import os
import re
import tomllib
from pathlib import Path
from typing import Any, Mapping

DEFAULTS: dict[str, Any] = {
    "paths": {
        "data_dir": "data",
    },
    "sip": {
        "host": "voip.asiatech.ir",
        "port": 5060,
        "domain": "",  # empty = same as host
        "local_port": 5070,
        "bind_ip": "0.0.0.0",
        "local_ip": "",  # empty = detect the route address
        "user_env": "ASIATECH_SIP_USER",
        "password_env": "ASIATECH_SIP_PASSWORD",
        "auth_user": "",  # empty = same as the SIP user
        "user_agent": "phone-agent",
    },
    "live": {
        "model": "gemini-live-duplex-1",
        "base_url": "wss://generativelanguage.googleapis.com",
        "auth_header": "x-goog-api-key",
        "token_env": "GEMINI_GATE_TOKEN",
        "uplink_chunk_ms": 100,   # documented 100-500; 40 only after an offline live-probe test
    },
    "guard": {
        "allowed_numbers": [],
        "allow_any_national": False,
        "premium_prefixes": ["0909", "909"],
        "max_calls_per_hour": 6,
        "max_calls_per_day": 20,
        "max_sessions_per_day": 5,
    },
    "storage": {
        "keep_days": 30,
    },
    "ports": {
        "sip": 5114,           # Asterisk SIP (inside WSL). Never advertise the Windows LAN address: see render.py
        "ami": 15038,
        "audiosocket": 19092,
        "control": 19093,      # daemon control port (127.0.0.1)
    },
    "answer": {
        "agent": "secretary-fa",
        "max_per_day": 20,     # free Live tier: 5 sessions per key per day
        "reg_expires": 20,     # the core seems to ring only the newest binding (the ONT refreshes ~every 10 min)
    },
    "thinker": {
        "enabled": True,
        "model": "gemini-3.5-flash-lite",   # measured 2026-12-21 through the gate: p50 1.2 s (gemini-helium low 2.8 s)
        "thinking_level": "minimal",       # bench: flash-lite minimal p50 1.2 s vs default 2.2 s
        "timeout_s": 3.0,
        "hint_channel": "video",            # hint-test 2026-12-21: video PASS; tools no effect; result = "Unknown function_result call_id"
        "post_call": True,                  # after the call: exact transcript + message from the audio
        "post_model": "gemini-helium",
        "post_fallback": "gemini-3.5-flash-lite",
        "plan_outbound": True,              # before an outbound call: a short plan from the task
        "plan_model": "gemini-helium",
    },
    "notify": {
        "telegram_token_env": "PA_TG_TOKEN",
        "telegram_api_root_env": "PA_TG_API_ROOT",
        "telegram_chat_id": "",
        "summary_model": "gemini-flash-latest",   # reads "who and what" from the transcript after each call
    },
    "asterisk": {
        "moddir": "/usr/lib/x86_64-linux-gnu/asterisk/modules",
        "datadir": "/usr/share/asterisk",
        "reg_expires": 300,
        "run_dir": "~/.phone-agent/ast",
    },
    "playout": {
        "policy": "trim",      # measured 2026-12-21: one continuous stream (out_0), ~470 ms lead, stop only at the end
        "target_ms": 300,
        "soft_ms": 600,        # above this, drop silent frames first
        "max_ms": 1500,
        "hard_max_ms": 6000,
    },
    "agents": {
        "dirs": ["local/agents", "agents/examples"],
    },
}


def project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def default_config_path() -> Path:
    return project_root() / "local" / "config.toml"


def _merge(base: dict, over: Mapping) -> dict:
    for k, v in over.items():
        if isinstance(v, Mapping) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = copy.deepcopy(v)
    return base


def load(path: str | os.PathLike | None = None) -> dict:
    """Defaults merged with the TOML file (if it exists)."""
    cfg = copy.deepcopy(DEFAULTS)
    p = Path(path) if path else default_config_path()
    if p.is_file():
        with open(p, "rb") as f:
            _merge(cfg, tomllib.load(f))
    if not cfg["sip"].get("domain"):
        cfg["sip"]["domain"] = cfg["sip"]["host"]
    return cfg


def get(cfg: Mapping, key: str, default: Any = None) -> Any:
    cur: Any = cfg
    for part in key.split("."):
        if not isinstance(cur, Mapping) or part not in cur:
            return default
        cur = cur[part]
    return cur


def data_dir(cfg: Mapping) -> Path:
    d = Path(get(cfg, "paths.data_dir", "data"))
    if not d.is_absolute():
        d = project_root() / d
    return d


def env_value(cfg: Mapping, key: str, env: Mapping[str, str] | None = None) -> str | None:
    """Value of the env var whose NAME is stored at config key `key`."""
    name = get(cfg, key)
    if not name:
        return None
    val = (env if env is not None else os.environ).get(name)
    return val if val else None


SECRET_KEYS = ("sip.password_env", "live.token_env")

_PATTERNS = [
    # digest response (quoted or bare)
    (re.compile(r'(?i)(\bresponse\s*=\s*)("[^"]*"|[^\s,;]+)'), r'\1"***"'),
    (re.compile(r'(?i)(\b(?:password|passwd|secret|token|auth_token)\s*[=:]\s*)("[^"]*"|[^\s,;&]+)'), r"\1***"),
    (re.compile(r"(?i)(x-goog-api-key\s*:\s*)\S+"), r"\1***"),
    (re.compile(r"(?i)(authorization\s*:\s*bearer\s+)\S+"), r"\1***"),
    (re.compile(r"(?i)([?&](?:key|auth_token)=)[^&\s]+"), r"\1***"),
]


def secret_values(cfg: Mapping | None, env: Mapping[str, str] | None = None) -> list[str]:
    if cfg is None:
        return []
    out = []
    for k in SECRET_KEYS:
        v = env_value(cfg, k, env)
        if v and len(v) >= 3:
            out.append(v)
    return out


def redact(text: str, cfg: Mapping | None = None, secrets: list[str] | None = None,
           env: Mapping[str, str] | None = None) -> str:
    """Mask digest response= values, password/token assignments and known secret values."""
    vals = list(secrets or []) + secret_values(cfg, env)
    for v in sorted(set(vals), key=len, reverse=True):
        if v and len(v) >= 3:
            text = text.replace(v, "***")
    for pat, rep in _PATTERNS:
        text = pat.sub(rep, text)
    return text
