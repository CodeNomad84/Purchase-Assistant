"""A protocol-compatible stand-in for ClamAV's clamd (INSTREAM + PING), for TESTS.

It speaks the real wire protocol (null-terminated commands, 4-byte big-endian chunk framing,
``stream: OK`` / ``stream: <sig> FOUND`` / ``... ERROR`` replies) but detects only the EICAR test
string. Real-ClamAV behaviour is verified separately (see docs); this is NOT a malware scanner.
"""

import asyncio
import struct
from dataclasses import dataclass, field

# Industry-standard harmless test string, assembled at runtime so this file is not itself flagged.
EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$" + b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


@dataclass
class FakeClamd:
    mode: str = "normal"  # normal | error | garbage | hang | drop | oversize_reply
    received: list[bytes] = field(default_factory=list)
    connections: int = 0
    server: asyncio.AbstractServer | None = None

    @property
    def address(self) -> str:
        assert self.server is not None
        port = self.server.sockets[0].getsockname()[1]
        return f"127.0.0.1:{port}"

    async def start(self) -> "FakeClamd":
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self

    async def stop(self) -> None:
        assert self.server is not None
        self.server.close()
        await self.server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        try:
            command = await reader.readuntil(b"\0")
            if self.mode == "drop":
                return
            if command == b"zPING\0":
                writer.write(b"PONG\0")
                await writer.drain()
                return
            assert command == b"zINSTREAM\0"
            data = b""
            while True:
                (size,) = struct.unpack("!I", await reader.readexactly(4))
                if size == 0:
                    break
                data += await reader.readexactly(size)
            self.received.append(data)
            if self.mode == "hang":
                await asyncio.sleep(30)
            elif self.mode == "error":
                reply = b"INSTREAM size limit exceeded. ERROR\0"
            elif self.mode == "garbage":
                reply = b"\xff\xfe not a clamd reply\0"
            elif self.mode == "oversize_reply":
                reply = b"A" * 10_000 + b"\0"
            elif EICAR in data:
                reply = b"stream: Win.Test.EICAR_HDB-1 FOUND\0"
            else:
                reply = b"stream: OK\0"
            if self.mode != "hang":
                writer.write(reply)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.CancelledError):
            pass
        finally:
            writer.close()
