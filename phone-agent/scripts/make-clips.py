"""Record an agent's fixed sentences ([clips] in the agent file) with Gemini TTS in the voice of the call model.

Usage: python scripts/make-clips.py secretary-fa [--only greeting,warning] [--force]
Writes <agent file without .toml>/<clip>.wav, for a list <clip>-1.wav, <clip>-2.wav ... (8 kHz mono, trimmed, one loudness).
gemini-live-duplex-1 speaks with the preset voice "Fola" unless the agent file names another; TTS has the same presets
and does not use the daily Live sessions. Write the ezafe with its kasra («منشیِ سجاد»); listen to every file once.
"""
import argparse, base64, io, json, os, sys, urllib.request, wave
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np
from scipy.signal import resample_poly
from phone_agent import config as C
from phone_agent.agent import spec
from phone_agent.runner import agent_dirs


def tts(cfg, text: str, voice: str, model: str) -> np.ndarray:
    body = {"contents": [{"parts": [{"text": text}]}], "generationConfig": {"responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}}}
    base = C.get(cfg, "live.base_url").replace("wss://", "https://").rstrip("/")
    req = urllib.request.Request(f"{base}/v1beta/models/{model}:generateContent", json.dumps(body).encode(), {
        "Content-Type": "application/json", "User-Agent": "phone-agent/1.0",
        C.get(cfg, "live.auth_header"): C.env_value(cfg, "live.token_env") or ""})
    d = base64.b64decode(json.loads(urllib.request.urlopen(req, timeout=60).read())
                         ["candidates"][0]["content"]["parts"][0]["inlineData"]["data"])
    rate = 24000
    if d[:4] == b"RIFF":
        with wave.open(io.BytesIO(d)) as w:
            rate, d = w.getframerate(), w.readframes(w.getnframes())
    return phone(np.frombuffer(d, "<i2").astype(float), rate)


def phone(x: np.ndarray, rate: int) -> np.ndarray:
    """8 kHz, silence cut off at both ends, the loudness of the model on the line."""
    x = resample_poly(x, 1, rate // 8000) if rate != 8000 else x
    loud = np.nonzero(abs(x) > 0.02 * abs(x).max())[0]
    x = x[max(0, loud[0] - 400):loud[-1] + 800]
    x = x * 3100 / np.sqrt((x[abs(x) > 300] ** 2).mean())
    return np.clip(x, -30000, 30000).astype("<i2")


def save(path, pcm: np.ndarray) -> None:
    path.parent.mkdir(exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(pcm.tobytes())


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("agent"); ap.add_argument("--only", default=""); ap.add_argument("--force", action="store_true")
    ap.add_argument("--model", default="gemini-3.8-flash-tts")
    a = ap.parse_args()
    cfg = C.load()
    f = next(d / f"{a.agent}.toml" for d in agent_dirs(cfg) if (d / f"{a.agent}.toml").exists())
    agent = spec.load(f)
    for name, texts in agent.clip_text.items():
        for file, text in spec.clip_files(f, name, texts):
            if (a.only and name not in a.only.split(",")) or (file.exists() and not a.force):
                continue
            pcm = tts(cfg, text, agent.voice or "Fola", a.model)
            save(file, pcm)
            print(f"{file.name}: {pcm.size / 8000:.1f} s", flush=True)
