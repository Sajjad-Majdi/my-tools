"""Test: read "who called and what they want" from a saved call folder (argument)."""
import os, sys, json
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from pathlib import Path
from phone_agent import config as C, notify
print(json.dumps(notify.summarize(C.load(), Path(sys.argv[1])), ensure_ascii=False))
