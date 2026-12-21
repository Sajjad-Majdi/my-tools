"""Asterisk AudioSocket server (spec 3.1).

Message = 1 byte kind, 2 bytes length (big-endian), payload.
0x01 UUID (16 raw bytes), 0x10 audio (slin16 LE, 8 kHz mono, 320 bytes = 20 ms), 0x03 DTMF, 0x00 hang up, 0xff error.
"""
from __future__ import annotations

import asyncio
import logging
import socket
import struct
import uuid
from typing import Awaitable, Callable

log = logging.getLogger("phone_agent.audiosocket")

KIND_HANGUP, KIND_UUID, KIND_DTMF, KIND_AUDIO, KIND_ERROR = 0x00, 0x01, 0x03, 0x10, 0xFF
FRAME_BYTES = 320  # 20 ms at 8 kHz, 16-bit mono


class AudioSocketConn:
    """One call leg. Incoming audio frames go to an asyncio.Queue; send_audio writes one frame."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.r, self.w = reader, writer
        self.call_uuid = ""
        self.frames: asyncio.Queue[bytes] = asyncio.Queue(maxsize=200)
        self.dtmf: asyncio.Queue[str] = asyncio.Queue()
        self.closed = asyncio.Event()
        self._partial = b""
        self.drops = 0

    async def read_uuid(self, timeout: float = 5.0) -> str:
        kind, payload = await asyncio.wait_for(self._read_msg(), timeout)
        if kind != KIND_UUID or len(payload) != 16:
            raise ValueError(f"first AudioSocket message was kind {kind:#x}, not UUID")
        self.call_uuid = str(uuid.UUID(bytes=payload))
        return self.call_uuid

    async def _read_msg(self) -> tuple[int, bytes]:
        head = await self.r.readexactly(3)
        kind, ln = head[0], struct.unpack(">H", head[1:3])[0]
        payload = await self.r.readexactly(ln) if ln else b""
        return kind, payload

    def _quickack(self) -> None:
        # Asterisk 20.6 does not set TCP_NODELAY on AudioSocket; an immediate ACK keeps frames from waiting ~20 ms.
        s = self.w.get_extra_info("socket")
        if s is not None and hasattr(socket, "TCP_QUICKACK"):
            try:
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_QUICKACK, 1)
            except OSError:
                pass

    async def pump(self) -> None:
        """Read until hang up. Audio is re-cut into exact 320-byte frames."""
        try:
            while True:
                kind, payload = await self._read_msg()
                self._quickack()
                if kind == KIND_AUDIO:
                    buf = self._partial + payload
                    n = len(buf) - len(buf) % FRAME_BYTES
                    for i in range(0, n, FRAME_BYTES):
                        if self.frames.full():
                            self.frames.get_nowait()  # drop the oldest, never block the socket
                            self.drops += 1
                        self.frames.put_nowait(buf[i:i + FRAME_BYTES])
                    self._partial = buf[n:]
                elif kind == KIND_DTMF:
                    self.dtmf.put_nowait(payload.decode("ascii", "replace"))
                elif kind == KIND_HANGUP:
                    break
                elif kind == KIND_ERROR:
                    log.warning("AudioSocket error from Asterisk: %r", payload[:16])
                    break
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.closed.set()

    async def send_audio(self, frame: bytes) -> None:
        if self.closed.is_set():
            return
        try:
            self.w.write(bytes([KIND_AUDIO]) + struct.pack(">H", len(frame)) + frame)
            await self.w.drain()
        except (ConnectionError, RuntimeError):
            self.closed.set()

    async def hangup(self) -> None:
        try:
            if not self.closed.is_set():
                self.w.write(bytes([KIND_HANGUP, 0, 0]))
                await self.w.drain()
        except (ConnectionError, RuntimeError):
            pass
        finally:
            self.closed.set()
            try:
                self.w.close()
            except Exception:
                pass


async def serve(host: str, port: int, on_call: Callable[[AudioSocketConn], Awaitable[None]]) -> asyncio.AbstractServer:
    async def handle(reader, writer):
        conn = AudioSocketConn(reader, writer)
        try:
            await conn.read_uuid()
        except Exception as e:
            log.warning("bad AudioSocket start: %s", e)
            writer.close()
            return
        await on_call(conn)

    return await asyncio.start_server(handle, host, port)
