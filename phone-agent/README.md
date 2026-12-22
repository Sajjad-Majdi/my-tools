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
| `call <number> --agent <name> [--task "..."] [--max-min N]` | One outbound call. If the answer daemon runs, it places the call; otherwise a one-shot run starts Asterisk, registers, calls, unregisters and stops. |
| `answer [--agent secretary-fa]` | Always-on: stays registered, answers incoming calls with the agent (rings `ring_seconds` first, one call at a time, a second caller gets busy), and sends "who called and what they want" to a Telegram bot (`[notify]`). Writes `data/daemon-status.json` every 30 s. |
| `status` | State of the running answer daemon. |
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
- The Asiatech core rejects every incoming call before it rings (no INVITE sent anywhere) while a binding carries
  Asterisk's `;line=` Contact parameter: registration uses `line=no` and identifies the server by IP.
- gemini-live-duplex-1 often skips tool calls (googleapis/python-genai#3577; 0 function_call in all our calls), so
  hang-up uses goodbye detection and the caller's message is read from the transcript by a text model.
- First real calls (mirrored mode): two-way audio, RTP jitter 0, loss 0; the model's reply delay is about
  1.5 to 2 s; the agent ended the call itself after a goodbye.
- Duplex: `interaction.created` arrives only after audio starts flowing; JSON events may come in binary frames;
  output is one continuous stream (~0.5 s lead); an empty audio chunk closes the session (1007).
- Persian works and sounds natural, although Google documents the model as optimised for English.
- Free tier: 1 concurrent Duplex session, 5 per day per key (reset at midnight Pacific time). The refusal comes about
  1.3 s after `interaction.create`, so `live/keys.py` remembers used-up keys (`data/live-keys.json`), pins the least
  used key and moves a refused call to the next key. Replays (`scripts/replay-test.py`) use the same limit.
- With tools declared, the model waits for a result that never comes and says "the system is slow". While the thinker
  is on, no tool is declared and the prompt says there is nothing to look up.
- Cutting in: Google's exact LOW strings (`agent/knobs.py`; `backchannel` / `interruption` in the agent file) plus
  pages that wait for the end of the caller's turn. Replay of one real call: 6-7 cut-ins before, 2-3 after.

## Always-on answering

1. Set `[notify] telegram_chat_id` in `local/config.toml`, and user env vars `PA_TG_TOKEN` (bot token) and,
   if the Bot API is filtered, `PA_TG_API_ROOT` (a relay root). Test: `scripts/notify-test.py`.
2. Mirrored WSL blocks unsolicited inbound traffic (Hyper-V firewall, default inbound Block), so incoming
   INVITEs never reach Asterisk until one rule allows them (admin PowerShell, once):
   `New-NetFirewallHyperVRule -Name PhoneAgent-SIP-In -DisplayName "Phone agent SIP in" -Direction Inbound -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -Protocol UDP -LocalPorts <ports.sip> -RemoteAddresses <SIP server IP> -Action Allow`
   Outbound calls do not need it (replies and RTP we start ourselves pass).
3. Start it hidden: `answer-hidden.vbs` (runs `answer-bg.cmd`, log and exit code in `data/daemon/`).
   For start at login, put a `.vbs` with the absolute path of `answer-bg.cmd` in the Startup folder.
   It starts again after a crash or when there is no network yet at boot (20 s, later 60 s; `data/daemon/restarts.log`);
   a clean stop (`pkill -TERM -f "phone_agent answer"` inside WSL) ends it. A second copy exits at once.
   With a VPN on this PC: run `scripts/wsl-setup-route.sh` once as root inside WSL. Asiatech's SIP server is
   185.98.113.196 but its sound comes from 185.98.113.211: through the VPN a call connects and stays silent both ways.
   Also exclude the sound servers (185.98.113.210 and .211) in the VPN app: the route alone brought only the outgoing sound back.
   The daemon then keeps the provider's /24 on the home line (`sip.media_nets` overrides the network).
4. Test without a phone: `scripts/fake-inbound.sh` (inside WSL) pushes a fake incoming call into the daemon.
   `scripts/reload-dialplan.sh` reloads a changed dialplan without dropping the registration.

### Recorded sentences and callers with no purpose

- `[clips]` in the agent file holds three fixed sentences: `greeting`, `warning`, `goodbye`. Record them once in the
  agent's own voice: `python scripts/make-clips.py secretary-fa` (Gemini TTS, same preset voice, no Live session). The files are
  `<agent file without .toml>/<clip>.wav`, 8 kHz mono. A list of sentences gives `<clip>-1.wav` ...: every call takes
  another one.
- The model greets live: `live/warm.py` creates the session at the first ring, keeps what it says and hands it over at
  the answer (`ring_seconds` = 2 is about what it needs). No word 1 s after the answer: the recorded greeting plays and
  the late live one stays muted. A caller who hangs up while it rings also uses one Live session.
- The thinker marks a caller as `time_waster` (prank, nonsense, endless chat). After 15 s, and when that lasts 8 s, the
  warning plays; if he goes on, the goodbye plays and the line closes, even while he talks. Silence and the time
  limit end with the same goodbye. Check the judgement without a call: `scripts/caller-kind-test.py`.

Every agent's prompt says the person on the line is never the owner: it does only the task of the call, refuses
new tasks from the other side, and wraps up after about one minute of unrelated talk.

## The thinker (`[thinker]`)

A fast text model (`gemini-3.5-flash-lite`, p50 about 1.2 to 1.5 s through the gate) reads the live transcript of
both sides and decides beside the voice model, never in the audio path: it ends the call when both sides are done,
keeps the caller's message, tracks the outbound task, and sends short hints for the voice model's next turns.
- Hints reach Duplex only as a "MY THOUGHTS" page (image) on the video input: the voice model takes it as its own thinking and never mentions it. Test 2: the thought was used within the same answer ("let me see... your code is 7421"). Measured (`scripts/hint-test.py`, 2026-12-21: video PASS,
  `interaction.update` tools no effect, a `function_result` without a call is rejected). Needs Pillow.
- After an incoming call, `gemini-helium` reads the call audio once and returns the exact transcript
  (`transcript_clean.jsonl`) and the message for the Telegram notice.
- Before an outbound call with `--task`, `gemini-helium` writes a short call plan into the voice model's instructions.
- A page is held until the caller has been quiet for 0.8 s and his sentence is final (or 2.5 s of quiet).
- Latency bench: `scripts/thinker-bench.py`.

Tests, inside WSL and without pytest: `python scripts/run-tests.py [test_module ...]`.

## Not built yet

Echo cancelling; owner recognition (caller ID or voice).
