# phone-agent

AI voice agents that make and answer real phone calls over a SIP line (built and tested on an Asiatech fiber
VoIP line in Iran), using Google's full-duplex model `gemini-live-duplex-1`.

```
mobile/PSTN <-> SIP provider <-> Asterisk (WSL, PJSIP) <-AudioSocket-> Python bridge <-WebSocket-> Gemini Live Duplex
```

- Full duplex: caller audio always streams to the model (100 ms chunks, 16 kHz), model audio always streams back
  (24 kHz -> 8 kHz). No push-to-talk, no local turn-taking; the model handles interruptions and backchannel.
- Per call: stereo recording (left = other person, right = agent), transcript, `call.json` with timings and usage.
- Safety: outbound only to allow-listed numbers, rate limits, max minutes per call, no dialplan path from an
  inbound call to an outbound one, secrets only from environment variables.

**Quick setup prompt for an agent:** "Set up phone-agent from its README on this Windows PC: create the WSL distro,
run scripts/wsl-setup.sh, set the three env vars, run the probes, then `pa.cmd selftest`."

## Setup (one time)

1. **WSL distro.** Download the Ubuntu 24.04 WSL image (about 357 MB) from
   `https://cloud-images.ubuntu.com/wsl/releases/24.04/current/ubuntu-noble-wsl-amd64-wsl.rootfs.tar.gz`, then:
   ```powershell
   wsl --import phone-agent C:\path\to\WSL\phone-agent .\ubuntu-noble-wsl-amd64-wsl.rootfs.tar.gz --version 2
   ```
2. **Packages.** `wsl -d phone-agent -u root -- bash scripts/wsl-setup.sh` (path as seen from WSL). It points apt
   at an Iranian mirror (`APT_MIRROR` to change), installs Asterisk 20, sox and a Python venv in `/home/pa/venv`
   (pip through `PIP_INDEX`), creates user `pa`. Run `wsl --terminate phone-agent` afterwards.
3. **Networking.** WSL must run in mirrored mode (`%UserProfile%\.wslconfig`: `[wsl2]` + `networkingMode=mirrored`,
   then `wsl --shutdown`). In the default NAT mode the router's SIP ALG never delivers the caller's RTP to WSL
   (one-way audio, measured). Mirrored mode affects every WSL distro on the PC.
4. **Secrets** as Windows *user* environment variables (never in files):
   - `ASIATECH_SIP_USER` - the SIP user (the line's number)
   - `ASIATECH_SIP_PASSWORD` - the SIP password (on Asiatech ONTs: Application > VOIP > Basic Settings)
   - `GEMINI_GATE_TOKEN` - the Gemini key, or a gate token when `live.base_url` points to a relay
5. **Config.** Copy `config.example.toml` to `local/config.toml`; set at least `guard.allowed_numbers`, and
   `live.base_url` if Gemini is reached through a relay. Agents live in `local/agents/*.toml`
   (examples in `agents/examples/`).

## Commands (`pa.cmd <command>` on Windows)

| Command | What it does |
|---|---|
| `probe secret\|dns\|options\|challenge\|ghost\|register\|unregister` | Safe SIP probes. `ghost` proves the password without creating a binding; `register --expires 60` binds for 60 s and reports whether the provider forks calls (`multi`) or replaces the other device (`replace`); always follow with `unregister`. A lockout guard allows at most 2 wrong-password answers per 24 h. |
| `live-probe <wav> --prompt "..."` | Streams a WAV to the model, logs every server event (`data/live-probe/`), no phone line. |
| `selftest` | No SIP: Asterisk plays a sound into a local channel bridged to the model. Proves Asterisk + AudioSocket + Live. |
| `call <number> --agent <name> [--task "..."] [--max-min N]` | One outbound call: start Asterisk, register, call, bridge to the model, unregister, stop. |
| `calls [-n 10]` | List recent calls with their end cause. |

Diagnostics in `scripts/`: `reg-check.py` (register through Asterisk with the SIP log, then unregister),
`ws-check.py` (open the model socket only), `mirror-test.sh` (apt mirrors).

Call folders: `data/calls/<time>_<in|out>_<id>/` with `audio.wav`, `transcript.jsonl`, `call.json`, `events.log`.

## Facts measured on the reference line (2026-12-21)

- Asiatech core: OpenSIPS (`Server: AT-GSSS`), digest MD5 without qop; a REGISTER without a Contact gets `200`
  for anyone, so only a REGISTER with a Contact proves the password. A second registration is accepted next to
  the ONT's (calls fork). The ONT's SIP ALG rewrites addresses; no external address settings are needed.
- Asterisk's own SIP DNS lookups stalled boot for about 60 s, so the config uses the resolved server address.
- A SIP message whose Via carries the PC's LAN address with a port that differs from the real source port makes
  the router's SIP ALG lose every reply, and that local port stays dead for a while: never set external addresses
  by hand; use mirrored networking and a fresh port if one goes silent.
- First real calls (mirrored mode): two-way audio, RTP jitter 0, loss 0; the model's reply delay is about
  1.5 to 2 s; the agent ended the call itself after a goodbye.
- Duplex: `interaction.created` arrives only after audio starts flowing; JSON events may come in binary frames;
  output is one continuous stream (~0.5 s lead); an empty audio chunk closes the session (1007).
- Persian works and sounds natural, although Google documents the model as optimised for English.
- Free tier: 1 concurrent Duplex session, 5 per day per key.

## Not built yet

Inbound answering daemon (`answer`), always-on registration, echo cancelling.
