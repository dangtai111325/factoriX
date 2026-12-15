"""Read-only protocol fixtures, bound to loopback by default."""

from __future__ import annotations

import asyncio
import socket
import struct
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager


@contextmanager
def classic_s7(host: str = '127.0.0.1', port: int = 0):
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
        reservation.bind((host, port))
        port = int(reservation.getsockname()[1])
    server.start_to(host, port)
    try:
        yield host, port
    finally:
        server.stop()


@asynccontextmanager
async def mc3e(host: str = '127.0.0.1', port: int = 0):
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

    server = await asyncio.start_server(handle, host, port)
    async with server:
        yield host, int(server.sockets[0].getsockname()[1]), requests


@asynccontextmanager
async def fins_tcp(host: str = '127.0.0.1', port: int = 0):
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

    server = await asyncio.start_server(handle, host, port)
    async with server:
        yield host, int(server.sockets[0].getsockname()[1]), requests


@asynccontextmanager
async def ads_tcp(host: str = '127.0.0.1', port: int = 0):
    """Loopback AMS/TCP fixture with symbol versions and read-only command assertions."""
    ams = struct.Struct('<6sH6sHHHIII')
    tcp = struct.Struct('<HI')
    target = bytes((192, 0, 2, 20, 1, 1))
    requests = []
    memory = {('GVL.Speed', 4): (0x4020, 4, 4, struct.pack('<f', 12.5)),
              ('GVL.Count', 19): (0x4020, 8, 4, struct.pack('<I', 73))}
    state = {'version': 1, 'fault_offset': None}

    def record(name, dtype, row):
        group, offset, width, _ = row
        label = name.encode('ascii')
        type_name = (b'REAL' if dtype == 4 else b'UDINT')
        tail = label + b'\0' + type_name + b'\0\0'
        return struct.pack('<IIIIIIHHH', 30 + len(tail), group, offset, width, dtype, 0, len(label), len(type_name), 0) + tail

    def read(group, offset, width):
        if offset == state['fault_offset']:
            return 0x0702, bytes(width)
        if group == 0xF008 and width == 1:
            return 0, bytes([state['version']])
        table = b''.join(record(name, dtype, row) for (name, dtype), row in memory.items())
        if group == 0xF00F:
            return 0, struct.pack('<IIIIII', len(memory), len(table), 0, 0, 0, 0)
        if group == 0xF00B:
            return 0, table
        for g, o, w, value in memory.values():
            if (group, offset, width) == (g, o, w):
                return 0, value
        return 0x0702, bytes(width)

    async def handle(reader, writer):
        try:
            while True:
                reserved, size = tcp.unpack(await reader.readexactly(tcp.size))
                if reserved or not ams.size <= size <= 65536:
                    return
                dst, dp, src, sp, cmd, flags, size, _, invoke = ams.unpack(await reader.readexactly(ams.size))
                body = await reader.readexactly(size)
                requests.append((cmd, body))
                route_error = 0
                if dst != target or dp != 851:
                    data, route_error = b'', 6
                elif cmd == 1:
                    data = struct.pack('<IBBH16s', 0, 3, 1, 4026, b'TwinCAT test')
                elif cmd == 4:
                    data = struct.pack('<IHH', 0, 5, 0)
                elif cmd == 2 and len(body) == 12:
                    code, value = read(*struct.unpack('<III', body))
                    data = struct.pack('<II', code, 0 if code else len(value)) + (b'' if code else value)
                elif cmd == 9 and len(body) > 16:
                    group, offset, width, write_len = struct.unpack_from('<IIII', body)
                    args = body[16:]
                    if write_len != len(args):
                        return
                    code = 0
                    if group == 0xF009:
                        name = args.rstrip(b'\0').decode('ascii')
                        value = next((record(n, dtype, row) for (n, dtype), row in memory.items() if n == name), b'')
                        code = 0 if value else 0x0710
                    elif group == 0xF080 and 1 <= offset <= 32 and len(args) == offset * 12:
                        rows = [read(*struct.unpack_from('<III', args, i * 12)) for i in range(offset)]
                        value = b''.join(struct.pack('<I', status) for status, _ in rows) + b''.join(v for _, v in rows)
                        if len(value) != width:
                            return
                    else:
                        return
                    data = struct.pack('<II', code, len(value)) + value
                else:
                    return
                response = ams.pack(src, sp, dst, dp, cmd, flags | 1, len(data), route_error, invoke) + data
                writer.write(tcp.pack(0, len(response)) + response)
                await writer.drain()
        except (asyncio.IncompleteReadError, OSError):
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(handle, host, port)
    async with server:
        yield host, int(server.sockets[0].getsockname()[1]), requests, state


@asynccontextmanager
async def ethernet_ip_tcp(host: str = '127.0.0.1', port: int = 0):
    """Loopback EtherNet/IP explicit requests with a small Logix tag list."""
    encap = struct.Struct('<HHII8sI')
    tags = {'MotorSpeed': (0xCA, struct.pack('<f', 18.25)), 'FixedCount': (0xC4, struct.pack('<i', 73)),
            'Program:Main.Temp': (0xCA, struct.pack('<f', 25.5))}
    calls = []

    def cip_reply(service, status=0, body=b''):
        return bytes((service | 0x80, 0, status, 0)) + body

    def cip(payload):
        if len(payload) < 2 or len(payload) < 2 + payload[1] * 2:
            return cip_reply(payload[0] if payload else 0, 0x13)
        service, words = payload[:2]
        path = payload[2:2 + words * 2]
        data = payload[2 + words * 2:]
        calls.append((service, path, data))
        if service == 0x4C:
            pos = 0
            pieces = []
            while pos + 2 <= len(path) and path[pos] == 0x91:
                n = path[pos + 1]
                pieces.append(path[pos + 2:pos + 2 + n].decode('ascii'))
                pos += 2 + n + (n & 1)
            value = tags.get('.'.join(pieces))
            if value is None:
                return cip_reply(service, 0x05)
            kind, raw = value
            return cip_reply(service, body=struct.pack('<H', kind) + raw)
        if service == 0x0A and len(data) >= 2:
            count = struct.unpack_from('<H', data)[0]
            if not 1 <= count <= 32 or len(data) < 2 + count * 2:
                return cip_reply(service, 0x13)
            starts = list(struct.unpack_from(f'<{count}H', data, 2)) + [len(data)]
            replies = [cip(data[start:stop]) for start, stop in zip(starts, starts[1:])]
            offset = 2 + 2 * len(replies)
            offsets = []
            for reply in replies:
                offsets.append(offset)
                offset += len(reply)
            body = struct.pack(f'<{count + 1}H', count, *offsets) + b''.join(replies)
            return cip_reply(service, 0x1E if any(reply[2] for reply in replies) else 0, body)
        if service == 0x55:
            attrs = [int.from_bytes(data[i:i+2], 'little') for i in range(2, len(data), 2)]
            if attrs != [1, 2]:
                return cip_reply(service, 0x08)
            body = b''
            for instance, (name, (dtype, _)) in enumerate(tags.items(), 1):
                text = name.encode('ascii')
                body += struct.pack('<IH', instance, len(text)) + text + struct.pack('<H', dtype)
            return cip_reply(service, body=body)
        if service == 0x52 and len(data) >= 4:
            size = struct.unpack_from('<H', data, 2)[0]
            end = 4 + size + (size & 1)
            if data[end:] != b'\x01\x00\x01\x00':
                return cip_reply(service, 0x05)
            return cip_reply(service, body=cip(data[4:4 + size]))
        if service in {0x01, 0x0E}:
            return cip_reply(service, body=struct.pack('<HHHBBHI', 1, 14, 1, 1, 0, 0, 42) + b'\x0bFactoriXSim\x03')
        return cip_reply(service, 0x08)

    async def handle(reader, writer):
        try:
            while True:
                command, length, session, _, context, options = encap.unpack(await reader.readexactly(encap.size))
                if length > 32768 or options:
                    return
                body = await reader.readexactly(length)
                if command == 0x65 and body == b'\x01\x00\x00\x00':
                    session = 0x12345678
                    data = body
                elif command == 0x66:
                    return
                elif command == 0x63:
                    product = b'FactoriXSim'
                    info = struct.pack('<H', 1) + struct.pack('>HH4s8x', 2, 44818, b'\x7f\x00\x00\x01')
                    info += struct.pack('<HHHBBHIB', 1, 14, 1, 1, 0, 0, 42, len(product)) + product + b'\x03'
                    data = struct.pack('<HHH', 1, 0x000c, len(info)) + info
                elif command == 0x6f and session == 0x12345678 and len(body) >= 16:
                    interface, _, items, address_type, addr_len, data_type, data_len = struct.unpack_from('<IHHHHHH', body)
                    if (interface, items, address_type, addr_len, data_type, data_len) != (0, 2, 0, 0, 0xB2, len(body) - 16):
                        return
                    reply = cip(body[16:])
                    data = struct.pack('<IHHHHHH', 0, 0, 2, 0, 0, 0xB2, len(reply)) + reply
                else:
                    return
                writer.write(encap.pack(command, len(data), session, 0, context, 0) + data)
                await writer.drain()
        except (asyncio.IncompleteReadError, OSError):
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(handle, host, port)
    async with server:
        yield host, int(server.sockets[0].getsockname()[1]), calls


@asynccontextmanager
async def bacnet_udp(host: str = '127.0.0.1', port: int = 0):
    """A BACnet/IP device with one readable analog object, bound to loopback by default."""
    from bacpypes3.app import Application
    from bacpypes3.local.analog import AnalogValueObject
    from bacpypes3.local.device import DeviceObject
    from bacpypes3.local.networkport import NetworkPortObject

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as reserve:
        reserve.bind((host, port))
        port = int(reserve.getsockname()[1])
    device = DeviceObject(objectIdentifier=('device', 1234), objectName='Fixture')
    network = NetworkPortObject(f'{host}:{port}', objectIdentifier=('network-port', 1), objectName='Fixture network')
    analog = AnalogValueObject(objectIdentifier=('analog-value', 1), objectName='Fixture temperature', presentValue=21.25, units='degreesCelsius')
    app = Application.from_object_list([device, network, analog])
    try:
        yield host, port
    finally:
        app.close()


async def _serve(host: str) -> None:
    import signal

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    async with AsyncExitStack() as fixtures:
        fixtures.enter_context(classic_s7(host, 1102))
        for start, port in (
            (mc3e, 5007), (fins_tcp, 9600), (ads_tcp, 48898),
            (ethernet_ip_tcp, 44818), (bacnet_udp, 47808),
        ):
            await fixtures.enter_async_context(start(host, port))
        print(f'Six read-only simulator endpoints started on {host}', flush=True)
        await stop.wait()


if __name__ == '__main__':
    import argparse
    import ipaddress

    parser = argparse.ArgumentParser(description='Read-only test fixtures; run on an isolated container network with no published ports.')
    parser.add_argument('--bind', type=ipaddress.IPv4Address, default='127.0.0.1', help='Loopback or the fixture container IP; wildcard binds are forbidden.')
    args = parser.parse_args()
    if args.bind.is_unspecified or args.bind.is_multicast or not (args.bind.is_private or args.bind.is_loopback):
        parser.error('Use a private or loopback IPv4 unicast address.')
    asyncio.run(_serve(str(args.bind)))
