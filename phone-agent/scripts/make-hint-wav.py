"""Make the test audio for hint-test.py: 8 s silence, a Persian question, silence to 22 s, the question again, 12 s
silence. 16 kHz mono. Speech from ElevenLabs (eleven_v4_turbo, voice Matilda) through the myproxy relay.
Env: ELEVENLABS_API_KEY, MYPROXY_TOKEN. Usage: python scripts/make-hint-wav.py out.wav"""
import json, os, sys, urllib.request, wave
TEXT = "ببخشید، کد پیگیری من چنده؟"
url = ("https://myproxy.ource--ode.workers.dev/api.elevenlabs.io/v1/text-to-speech/XrExE9yKIg1WjnnlVkGX"
       "?output_format=pcm_16000")
req = urllib.request.Request(url, json.dumps({"text": TEXT, "model_id": "eleven_v4_turbo"}).encode(),
                             headers={"xi-api-key": os.environ["ELEVENLABS_API_KEY"], "x-proxy-token": os.environ["MYPROXY_TOKEN"],
                                      "Content-Type": "application/json", "User-Agent": "phone-agent/1.0"})
speech = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=60).read()
sil = lambda s: b"\x00\x00" * int(16000 * s)
q = len(speech) / 32000
pcm = sil(8) + speech + sil(max(1, 22 - 8 - q)) + speech + sil(12)
with wave.open(sys.argv[1], "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(pcm)
print(f"question {q:.1f} s, total {len(pcm) / 32000:.1f} s")
