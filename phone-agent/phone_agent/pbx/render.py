"""Render the private Asterisk instance config (spec 2.5). Linux (WSL) only.

Only the listed ${KEY} placeholders are replaced; Asterisk's own ${...} dialplan variables stay as they are.
Secrets go to a tmpfs folder (mode 0700, files 0600) and are deleted at stop.
"""
from __future__ import annotations

import os
import secrets
import shutil
import ipaddress
import socket
import subprocess
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parents[2] / "asterisk" / "templates"


def _sub(text: str, values: dict[str, str]) -> str:
    for k, v in values.items():
        text = text.replace("${" + k + "}", str(v))
    return text


def nat_transport_lines(sip_port: int) -> list[str]:
    """WSL in NAT mode: our addresses must be the Windows address, or the ONT's SIP ALG will not rewrite them.

    PA_HOST_IP (set by pa.cmd) is the Windows source address towards the SIP server. When the WSL address differs,
    Asterisk advertises PA_HOST_IP in Via, Contact and SDP and treats the WSL subnet as local.
    """
    host_ip = os.environ.get("PA_HOST_IP", "").strip()
    out = subprocess.run(["ip", "-4", "-o", "addr", "show", "scope", "global"], capture_output=True, text=True).stdout
    nets = [ipaddress.ip_interface(line.split()[3]) for line in out.splitlines() if len(line.split()) > 3]
    if not nets:
        return []
    if any(str(n.ip) == host_ip for n in nets):
        return []  # mirrored networking: nothing to rewrite
    if not host_ip:
        raise RuntimeError("WSL is in NAT mode and PA_HOST_IP is not set: start through pa.cmd")
    lines = [f"local_net={n.network}" for n in nets] + ["local_net=127.0.0.0/8"]
    lines += [f"external_signaling_address={host_ip}", f"external_signaling_port={sip_port}",
              f"external_media_address={host_ip}"]
    return lines


def _check_secret(v: str, name: str) -> str:
    if v != v.strip() or "\n" in v or "\r" in v:
        raise RuntimeError(f"{name} has edge spaces or a newline; fix the env var")
    return v.replace(";", "\\;")


def secrets_dir() -> Path:
    base = Path("/dev/shm") if Path("/dev/shm").is_dir() else Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
    d = base / f"phone-agent-{os.getuid()}"
    d.mkdir(mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def _write_secret(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def render(cfg: dict, run_dir: Path, register: bool, reg_expires: int = 300, daemon: bool = False,
           ring_s: int = 3) -> str:
    """Write every config file. Returns the per-start AMI secret."""
    sip, ports, ast = cfg["sip"], cfg["ports"], cfg.get("asterisk", {})
    user = os.environ.get(sip["user_env"], "")
    password = os.environ.get(sip["password_env"], "")
    if not user or not password:
        raise RuntimeError(f"env vars {sip['user_env']} / {sip['password_env']} are not set")
    etc = run_dir / "etc"
    for sub in ("etc", "var/lib", "var/spool", "var/log", "run", "agi"):
        (run_dir / sub).mkdir(parents=True, exist_ok=True)
    sec = secrets_dir()
    values = {
        "RUN": str(run_dir), "MODDIR": ast.get("moddir", "/usr/lib/x86_64-linux-gnu/asterisk/modules"),
        "DATADIR": ast.get("datadir", "/usr/share/asterisk"), "SECRETS": str(sec),
        "UA": sip.get("user_agent", "phone-agent"), "SIP_PORT": ports["sip"], "SIP_HOST": sip["host"],
        "SIP_HOST_PORT": sip["port"],
        # Asterisk's own SIP DNS lookups (NAPTR/SRV/AAAA) stall boot for ~60 s here: use the resolved address.
        "SIP_HOST_IP": socket.gethostbyname(sip["host"]), "SIP_USER": user, "SIP_DOMAIN": sip.get("domain") or sip["host"],
        "REG_EXPIRES": reg_expires,
        # daemon: stay registered for good (retry for ever after a network loss, except a wrong password), and
        # send OPTIONS every 25 s so the router's UDP mapping stays open for incoming INVITEs.
        "REG_RETRY": 60 if daemon else 120, "REG_MAX_RETRIES": 100000 if daemon else 2,
        "QUALIFY": 25 if daemon else 0, "ANSWER": 1 if daemon else 0, 
        "RING": max(0, int(ring_s)) + 0.5,   # the model needs about 2.6 s from the first ring to its first word
        "AMI_PORT": ports["ami"], "AS_PORT": ports["audiosocket"],
        # "external" = advertise the Windows address (review H1). Measured 2026-12-21: WinNAT remaps the source port;
        # a Via with the Windows LAN address and the old port makes the ONT's SIP ALG lose every reply, and that
        # local port stays dead for a while. With "none" (the WSL address) the core answers by rport.
        "TRANSPORT_EXTRA": "\n".join(list(sip.get("transport_extra", [])) + (
            nat_transport_lines(int(ports["sip"])) if sip.get("nat_mode", "none") == "external" else [])),
    }
    values["REGISTRATION"] = _sub((TEMPLATES / "registration.tmpl").read_text(), values) if register else ""
    for name in ("asterisk.conf", "pjsip.conf", "manager.conf", "extensions.conf"):
        (etc / name).write_text(_sub((TEMPLATES / f"{name}.tmpl").read_text(), values))
    for name in ("modules.conf", "rtp.conf", "logger.conf"):
        shutil.copy(TEMPLATES / name, etc / name)
    auth_user = sip.get("auth_user") or user
    _write_secret(sec / "pjsip_auth.conf",
                  f"[asiatech-auth]\ntype=auth\nauth_type=userpass\nusername={auth_user}\n"
                  f"password={_check_secret(password, sip['password_env'])}\n")
    ami_secret = secrets.token_urlsafe(24)
    _write_secret(sec / "manager_user.conf",
                  f"[pa]\nsecret={ami_secret}\ndeny=0.0.0.0/0.0.0.0\npermit=127.0.0.1/255.255.255.255\n"
                  "read=call,dtmf,user,system\nwrite=originate,call,system\n")
    return ami_secret


def wipe_secrets() -> None:
    d = secrets_dir()
    for f in d.glob("*"):
        try:
            f.unlink()
        except OSError:
            pass
