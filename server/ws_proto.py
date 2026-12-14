"""Zero-dependency RFC 6455 WebSocket implementation over Python asyncio."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import struct
from typing import Any, Optional

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class WebSocketClosed(Exception):
    pass


class AsyncWebSocket:
    """Lightweight RFC 6455 WebSocket connection wrapper."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        remote: str = "",
    ):
        self.reader = reader
        self.writer = writer
        self.remote = remote
        self._write_lock = asyncio.Lock()
        self.closed = False

    @staticmethod
    def build_accept_key(client_key: str) -> str:
        digest = hashlib.sha1((client_key.strip() + WS_GUID).encode("utf-8")).digest()
        return base64.b64encode(digest).decode("ascii")

    async def send_frame(self, opcode: int, payload: bytes) -> None:
        if self.closed:
            raise WebSocketClosed()
        header = bytearray()
        header.append(0x80 | (opcode & 0x0F))
        length = len(payload)
        if length < 126:
            header.append(length)
        elif length < 65536:
            header.append(126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(127)
            header.extend(struct.pack("!Q", length))
        async with self._write_lock:
            if self.closed:
                raise WebSocketClosed()
            try:
                self.writer.write(bytes(header) + payload)
                await self.writer.drain()
            except (ConnectionError, OSError, RuntimeError) as exc:
                self.closed = True
                raise WebSocketClosed() from exc

    async def send_text(self, text: str) -> None:
        await self.send_frame(0x1, text.encode("utf-8"))

    async def send_json(self, obj: Any) -> None:
        await self.send_text(json.dumps(obj, ensure_ascii=False))

    async def send_ping(self, payload: bytes = b"hb") -> None:
        await self.send_frame(0x9, payload)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        if self.closed:
            return
        try:
            payload = struct.pack("!H", code) + reason.encode("utf-8")[:120]
            await self.send_frame(0x8, payload)
        except Exception:
            pass
        self.closed = True
        try:
            self.writer.close()
        except Exception:
            pass

    async def recv_text(self, max_bytes: int = 8 * 1024 * 1024) -> Optional[str]:
        """Receive next text message; handles control frames and fragmentation."""
        fragments = bytearray()
        collecting = False

        while not self.closed:
            try:
                head = await self.reader.readexactly(2)
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                self.closed = True
                return None

            b1, b2 = head[0], head[1]
            fin = (b1 & 0x80) != 0
            opcode = b1 & 0x0F
            masked = (b2 & 0x80) != 0
            length = b2 & 0x7F

            try:
                if length == 126:
                    length = struct.unpack("!H", await self.reader.readexactly(2))[0]
                elif length == 127:
                    length = struct.unpack("!Q", await self.reader.readexactly(8))[0]
                if length > max_bytes:
                    await self.close(1009, "Message too big")
                    return None
                mask_key = await self.reader.readexactly(4) if masked else b""
                payload = await self.reader.readexactly(length) if length else b""
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                self.closed = True
                return None

            if masked and payload:
                payload = bytes(
                    payload[i] ^ mask_key[i & 3] for i in range(len(payload))
                )

            if opcode == 0x8:  # Close
                await self.close(1000)
                return None
            if opcode == 0x9:  # Ping
                try:
                    await self.send_frame(0xA, payload)
                except WebSocketClosed:
                    return None
                continue
            if opcode == 0xA:  # Pong
                continue
            if opcode in (0x1, 0x2):  # Text or Binary
                fragments = bytearray(payload)
                collecting = not fin
                if fin:
                    return fragments.decode("utf-8", errors="replace")
            elif opcode == 0x0 and collecting:  # Continuation
                fragments.extend(payload)
                if len(fragments) > max_bytes:
                    await self.close(1009, "Message too big")
                    return None
                if fin:
                    return fragments.decode("utf-8", errors="replace")
        return None
