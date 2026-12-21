"""Per-call folder (spec 3.8): audio.wav, transcript.jsonl, call.json, events.log, notes.md."""
from __future__ import annotations

import json
import shutil
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path


class CallStore:
    def __init__(self, data_dir: Path, direction: str, call_id: str | None = None):
        self.id = call_id or uuid.uuid4().hex
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        self.dir = data_dir / "calls" / f"{stamp}_{'in' if direction == 'inbound' else 'out'}_{self.id[:8]}"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._ev = open(self.dir / "events.log", "a", encoding="utf-8")
        self._tr = open(self.dir / "transcript.jsonl", "a", encoding="utf-8")
        self.t0 = time.monotonic()

    def ms(self) -> int:
        return int((time.monotonic() - self.t0) * 1000)

    def event(self, text: str) -> None:
        self._ev.write(f"{self.ms():>8} {text}\n")
        self._ev.flush()

    def transcript(self, role: str, text: str, t_start_ms: int, t_end_ms: int) -> None:
        self._tr.write(json.dumps({"t_start_ms": t_start_ms, "t_end_ms": t_end_ms, "role": role, "text": text},
                                  ensure_ascii=False) + "\n")
        self._tr.flush()

    def note(self, text: str) -> None:
        with open(self.dir / "notes.md", "a", encoding="utf-8") as f:
            f.write(f"- {datetime.now():%H:%M:%S} {text}\n")

    def finish(self, meta: dict) -> None:
        (self.dir / "call.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        for f in (self._ev, self._tr):
            try:
                f.close()
            except Exception:
                pass


def prune(data_dir: Path, keep_days: int) -> int:
    root, n = data_dir / "calls", 0
    if not root.exists():
        return 0
    cut = datetime.now() - timedelta(days=keep_days)
    for d in root.iterdir():
        try:
            if d.is_dir() and datetime.strptime(d.name[:17], "%Y-%m-%d_%H%M%S") < cut:
                shutil.rmtree(d)
                n += 1
        except ValueError:
            continue
    return n
