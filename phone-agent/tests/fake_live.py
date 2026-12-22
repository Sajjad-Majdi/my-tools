"""Fake Live Interactions server for tests (spec S4a). Replays the event shapes of the docs."""
from __future__ import annotations

import asyncio
import base64
import json

import websockets


class FakeLive:
    def __init__(self, tool_call: bool = True, reconnect: bool = False, audio_ms: int = 600, level: int = 1):
        self.tool_call = tool_call
        self.reconnect = reconnect
        self.audio_ms = audio_ms
        self.level = level
        self.received: list[dict] = []
        self.headers: list[dict] = []
        self.audio_bytes_in = 0
        self.server = None
        self.port = 0

    async def start(self):
        self.server = await websockets.serve(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def stop(self):
        self.server.close()
        await self.server.wait_closed()

    @property
    def url(self):
        return f"ws://127.0.0.1:{self.port}"

    async def _handle(self, ws):
        self.headers.append(dict(ws.request.headers))
        async for raw in ws:
            ev = json.loads(raw)
            t = ev.get("event_type")
            if t != "input.audio.append":
                self.received.append(ev)
            if t == "interaction.create":
                await ws.send(json.dumps({"event_type": "interaction.created", "interaction_id": "int-1"}))
                pcm = self.level.to_bytes(2, "little") * (24 * self.audio_ms)  # 24 kHz mono
                await ws.send(json.dumps({"event_type": "output.audio.start", "stream_id": "s1"}))
                for i in range(0, len(pcm), 4800):
                    await ws.send(json.dumps({"event_type": "output.audio.append", "stream_id": "s1",
                                              "data": base64.b64encode(pcm[i:i + 4800]).decode()}))
                await ws.send(json.dumps({"event_type": "output.audio.stop", "stream_id": "s1"}))
                await ws.send(json.dumps({"event_type": "output.transcript.start", "transcript_id": "t1", "source": "model"}))
                await ws.send(json.dumps({"event_type": "output.transcript.delta", "transcript_id": "t1", "source": "model",
                                          "transcription_type": "interim", "text": "سل"}))
                await ws.send(json.dumps({"event_type": "output.transcript.delta", "transcript_id": "t1", "source": "model",
                                          "transcription_type": "final", "text": "سلام"}))
                await ws.send(json.dumps({"event_type": "output.transcript.stop", "transcript_id": "t1", "source": "model",
                                          "transcription_type": "final"}))
                await ws.send(json.dumps({"event_type": "interaction.status_update", "status": "active",
                                          "total_audio_seconds": 1.0}))
                if self.tool_call:
                    await ws.send(json.dumps({"event_type": "function_call", "call_id": "c1", "name": "end_call",
                                              "arguments": {"reason": "done"}}))
                if self.reconnect:
                    await ws.send(json.dumps({"event_type": "interaction.requires_reconnection"}))
            elif t == "input.audio.append":
                self.audio_bytes_in += len(base64.b64decode(ev["data"]))
            elif t == "interaction.connect":
                await ws.send(json.dumps({"event_type": "interaction.created", "interaction_id": ev.get("id")}))
            elif t == "interaction.complete":
                await ws.send(json.dumps({"event_type": "interaction.completed", "total_audio_seconds": 2.0}))
                await ws.close()
                return
