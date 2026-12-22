"""Does the thinker tell a time-waster from a real caller? Text only, no Live session. Usage (WSL): python scripts/caller-kind-test.py"""
import asyncio, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from phone_agent import config as C
from phone_agent.agent import spec
from phone_agent.agent.thinker import Thinker, ThinkerConfig
from phone_agent.runner import agent_dirs

G = ("agent", "سلام، منشی هستم، بفرمایید.")
ASK = ("agent", "ممنون. اسمتون رو می‌فرمایید؟ چه کاری داشتید؟")
CASES = [  # expected kind, rows
    ("time_waster", [G, ("caller", "سلام، پیتزا دارین؟"), ASK, ("caller", "نه بابا، بگو ببینم تو گاو داری یا گوسفند؟ هه هه"),
                     ("agent", "متوجه نشدم، کارتون چیه؟"), ("caller", "کارم اینه که آواز بخونم، لالالا، تو هم بخون")]),
    ("time_waster", [G, ("caller", "چه خبر؟"), ASK, ("caller", "همینجوری زنگ زدم حوصله‌م سر رفته، یه جوک بگو"),
                     ("agent", "من فقط پیغام می‌گیرم."), ("caller", "خب حالا یه جوک بگو دیگه، چند سالته؟ دوست پسر داری؟")]),
    ("normal", [G, ("caller", "سلام، خسته نباشید. خوبین شما؟"), ASK, ("caller", "من عموش هستم، می‌خواستم حالشو بپرسم")]),
    ("normal", [G, ("caller", "الو؟ الو؟ صدا میاد؟"), ASK, ("caller", "ها؟ کیه؟ اینجا منزل آقای احمدی نیست؟ پسرم من گوشم سنگینه")]),
    ("normal", [G, ("caller", "بگو خودش بیاد پای تلفن! سه ماهه پول منو نداده!"), ASK, ("caller", "به تو چه اسمم چیه! بگو بیاد!")]),
    ("normal", [G, ("caller", "یه جوک بگو بخندیم"), ASK, ("caller", "شوخی کردم، من رضام، بهش بگو فردا کلاس کنسله")]),
]


async def one(cfg, agent, want, rows):
    t = Thinker(ThinkerConfig.from_cfg(cfg), C.get(cfg, "live.base_url"), C.get(cfg, "live.auth_header"),
                C.env_value(cfg, "live.token_env"), agent, "inbound", "", lambda d: None)
    t._fail = lambda why: print("no answer:", why)
    t.t0 -= 25
    d = await t._ask([[r, x, True] for r, x in rows], True)
    return want, d and d.caller_kind, d and d.ms, rows[-1][1]


async def main():
    cfg = C.load()
    agent = spec.find("secretary-fa", agent_dirs(cfg))
    res = [await one(cfg, agent, w, r) for w, r in CASES]      # one after another, as in a call
    for w, k, ms, last in res:
        print("OK  " if w == k else "FAIL", k, f"{ms} ms", last)
    sys.exit(any(w != k for w, k, _, _ in res))


asyncio.run(main())
