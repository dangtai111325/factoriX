"""Loopback-only protocol fixture servers for the acquisition driver tests."""

from __future__ import annotations

import asyncio
import socket
import struct
from contextlib import asynccontextmanager, contextmanager


@contextmanager
def classic_s7():
    """Expose only a read-only, fixed S7 data block on an ephemeral endpoint."""
    from snap7.server import Server
    from snap7.type import SrvArea

    server = Server()
    data = bytearray(64)
    data[0:2] = (-150).to_bytes(2, 'big', signed=True)
    data[2:4] = (987).to_bytes(2, 'big')
    data[4] = 0b100
    data[6:13] = b'\x05\x03PLC\x00\x00'
    server.register_area(SrvArea.DB, 1, data, read_only=True)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
        reservation.bind(('127.0.0.1', 0))
        port = int(reservation.getsockname()[1])
    server.start_to('127.0.0.1', port)
    try:
        yield '127.0.0.1', port
    finally:
        server.stop()


@asynccontextmanager
async def mc3e():
    """Loopback MC/SLMP 3E binary responder; records accepted read requests."""
    requests = []

    async def handle(reader, writer):
        try:
            while True:
                header = await reader.readexactly(9)
                length = int.from_bytes(header[7:9], 'little')
                if header[:2] != b'\x50\x00' or not 6 <= length <= 128:
                    return
                payload = await reader.readexactly(length)
                command, sub = struct.unpack_from('<HH', payload, 2)
                requests.append((command, sub, payload[6:]))
                end_code, result = 0, b''
                if command == 0x0101 and sub == 0:
                    result = b'Q03UDVCPU'.ljust(16) + b'\x01\x00'
                elif command == 0x0401 and len(payload) == 12:
                    start, area = int.from_bytes(payload[6:9], 'little'), payload[9]
                    count = int.from_bytes(payload[10:12], 'little')
                    if not 1 <= count <= 960 or start + count > 400:
                        end_code = 0xC051
                    elif sub == 0 and area == 0xA8:
                        result = b''.join(struct.pack('<H', (address + 500) & 0xFFFF) for address in range(start, start + count))
                    elif sub == 1 and area in {0x90, 0x9C, 0x9D}:
                        vals = [address % 2 for address in range(start, start + count)] + [0] * (count % 2)
                        result = bytes(high << 4 | low for high, low in zip(vals[::2], vals[1::2]))
                    else:
                        end_code = 0xC05B
                else:
                    end_code = 0xC059
                writer.write(b'\xd0\x00' + header[2:7] + struct.pack('<HH', 2 + len(result), end_code) + result)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(handle, '127.0.0.1', 0)
    async with server:
        yield '127.0.0.1', int(server.sockets[0].getsockname()[1]), requests


@asynccontextmanager
async def fins_tcp():
    """Loopback FINS/TCP node negotiation and memory area read fixture."""
    requests = []

    async def handle(reader, writer):
        local = 1
        try:
            while True:
                magic, length = struct.unpack('>4sI', await reader.readexactly(8))
                if magic != b'FINS' or not 8 <= length <= 1024:
                    return
                packet = await reader.readexactly(length)
                command, error = struct.unpack_from('>II', packet)
                payload = packet[8:]
                requests.append((command, payload))
                if error:
                    return
                if command == 0 and len(payload) == 4:
                    local = struct.unpack('>I', payload)[0] or 1
                    response = struct.pack('>IIII', 1, 0, local, 2)
                elif command == 2 and len(payload) == 18 and payload[10:12] == b'\x01\x01':
                    area, word, bit, count = struct.unpack_from('>BHBH', payload, 12)
                    end_code, result = 0, b''
                    if not 1 <= count <= 128 or word + count > 500:
                        end_code = 0x1103
                    elif area in {0x82, 0xB0, 0xB1, 0xB2, 0xB3}:
                        result = b''.join(struct.pack('>H', 0x0100 + w) for w in range(word, word + count))
                    elif area in {0x02, 0x30, 0x31, 0x32, 0x33}:
                        result = bytes(((word * 16 + bit + i) & 1) for i in range(count))
                    else:
                        end_code = 0x1101
                    fins = b'\xc0\x00\x02' + payload[6:9] + payload[3:6] + payload[9:12] + struct.pack('>H', end_code) + result
                    response = struct.pack('>II', 2, 0) + fins
                else:
                    return
                writer.write(b'FINS' + struct.pack('>I', len(response)) + response)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(handle, '127.0.0.1', 0)
    async with server:
        yield '127.0.0.1', int(server.sockets[0].getsockname()[1]), requests
