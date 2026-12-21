"""Check: open (and close) the Live WebSocket through the configured base URL. No session is created."""
import asyncio, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from phone_agent import config as C
from phone_agent.runner import live_cfg
from phone_agent.live.client import LiveSession
async def main():
    t = time.monotonic(); s = LiveSession(live_cfg(C.load())); await s.open()
    print("open ok in", round(time.monotonic() - t, 2), "s, key", s.key_id); await s.close()
asyncio.run(main())
