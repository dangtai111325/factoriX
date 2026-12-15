"""Read-only TwinCAT ADS client over AMS/TCP; no server-side symbol handles."""
from __future__ import annotations

import asyncio
import struct
import time
from collections import OrderedDict
from typing import Any

from factorix.domain.network import AllowedEndpoint, NetworkPolicyError, assert_allowed
from factorix.domain.source_address import validate_address_patch
from factorix.modules.protocols import BeckhoffAdsConfig
from factorix_acquisition.connectors._plc_codec import decode_scalar, scalar_size
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.driver_contract import BrowseResult, DriverHealth, ReadResult, TestConnectionResult, TestStageResult
from factorix_acquisition.mapping import field_address
from factorix_acquisition.timeutil import now_iso

_AMS = struct.Struct('<6sH6sHHHIII')
_TCP = struct.Struct('<HI')
_ENTRY = struct.Struct('<IIIIIIHHH')
_READ_INFO, _READ, _READ_STATE, _READ_WRITE = 1, 2, 4, 9
_INFO_BY_NAME, _VERSION, _UPLOAD_INFO, _UPLOAD, _SUM_READ = 0xF009, 0xF008, 0xF00F, 0xF00B, 0xF080
_TABLE_CAP = 512 * 1024
_TYPES = {2: 'int16', 3: 'int32', 4: 'float32', 5: 'float64', 16: 'int8', 17: 'uint8',
          18: 'uint16', 19: 'uint32', 20: 'int64', 21: 'uint64', 30: 'string', 33: 'bool'}


def _net_id(text: str) -> bytes:
    return bytes(int(part) for part in text.split('.'))


def _entry(data: bytes, pos: int = 0) -> tuple[int, int, int, int, str, int]:
    if len(data) - pos < _ENTRY.size:
        raise ConnectorError('PROTOCOL', 'Truncated ADS symbol entry.')
    length, group, offset, size, data_type, _, name_len, type_len, doc_len = _ENTRY.unpack_from(data, pos)
    end = pos + length
    name_start = pos + _ENTRY.size
    if length < _ENTRY.size + name_len + type_len + doc_len + 3 or end > len(data) or not 1 <= name_len <= 256:
        raise ConnectorError('PROTOCOL', 'Invalid ADS symbol entry size.')
    raw = data[name_start:name_start + name_len]
    if b'\0' in raw or data[name_start + name_len] != 0:
        raise ConnectorError('PROTOCOL', 'Invalid ADS symbol entry name.')
    return group, offset, size, data_type, raw.decode('utf-8', 'replace'), end


class BeckhoffAdsDriver:
    can_write = False
    protocol_key = 'beckhoff_ads'

    def __init__(self, config: dict[str, Any], allowlist: list[AllowedEndpoint], credential: str | None = None):
        if credential:
            raise ConnectorError('CONFIG', 'Configure the TwinCAT ADS route on the target before connecting.')
        try:
            self.config = BeckhoffAdsConfig.model_validate(config)
        except ValueError:
            raise ConnectorError('CONFIG', 'Invalid TwinCAT host, AMS Net ID or ADS port.') from None
        self._allowlist = allowlist
        self._target = _net_id(self.config.target_ams_net_id)
        self._source = _net_id(self.config.source_ams_net_id)
        self._source_port = self.config.source_ads_port or 32905
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._invoke = 0
        self._lock = asyncio.Lock()
        self._symbols: OrderedDict[str, tuple[int, int, int, int]] = OrderedDict()
        self._version: bytes | None = None

    async def _open(self):
        if self._writer is not None:
            return
        cfg = self.config
        try:
            addresses = await asyncio.to_thread(assert_allowed, cfg.host, cfg.port, self._allowlist, scheme='ads')
            self._reader, self._writer = await asyncio.open_connection(next((ip for ip in addresses if ':' not in ip), addresses[0]), cfg.port)
        except NetworkPolicyError as exc:
            raise ConnectorError(exc.code, str(exc)) from None
        except OSError:
            raise ConnectorError('NETWORK', 'Cannot open the TwinCAT AMS/TCP connection.') from None

    async def connect(self):
        async with asyncio.timeout(self.config.timeout_ms / 1000):
            async with self._lock:
                await self._open()

    async def _close(self):
        writer, self._writer, self._reader = self._writer, None, None
        self._symbols.clear()
        self._version = None
        if writer is not None:
            writer.close()
            try:
                async with asyncio.timeout(0.5):
                    await writer.wait_closed()
            except (TimeoutError, OSError):
                pass

    async def close(self):
        async with self._lock:
            await self._close()

    async def health(self):
        return DriverHealth(self._writer is not None and not self._writer.is_closing())

    async def _exchange(self, command: int, payload: bytes, max_payload: int) -> bytes:
        if command not in {_READ_INFO, _READ, _READ_STATE, _READ_WRITE}:
            raise ConnectorError('UNSUPPORTED', 'Only read-only ADS commands are permitted.')
        assert self._writer is not None and self._reader is not None
        self._invoke = (self._invoke + 1) & 0xffffffff
        target_port = self.config.target_ads_port
        frame = _AMS.pack(self._target, target_port, self._source, self._source_port, command, 4, len(payload), 0, self._invoke) + payload
        try:
            self._writer.write(_TCP.pack(0, len(frame)) + frame)
            await self._writer.drain()
            reserved, length = _TCP.unpack(await self._reader.readexactly(_TCP.size))
            if reserved or not _AMS.size <= length <= _AMS.size + max_payload:
                raise ConnectorError('PROTOCOL', 'Invalid AMS/TCP response length or framing.')
            header = await self._reader.readexactly(_AMS.size)
            dst, dp, src, sp, cmd, state, size, error, ref = _AMS.unpack(header)
            if (dst, dp, src, sp, cmd, ref) != (self._source, self._source_port, self._target, target_port, command, self._invoke) or state & 5 != 5 or size != length - _AMS.size:
                raise ConnectorError('PROTOCOL', 'AMS response did not match the request.')
            data = await self._reader.readexactly(size)
        except (OSError, asyncio.IncompleteReadError):
            raise ConnectorError('NETWORK', 'The TwinCAT AMS/TCP connection was interrupted.') from None
        if error:
            raise ConnectorError('ADS_ROUTE', f'TwinCAT AMS route or ADS port rejected the request (0x{error:04x}).')
        if len(data) < 4:
            raise ConnectorError('PROTOCOL', 'Truncated ADS response.')
        return data

    @staticmethod
    def _data(response: bytes, count: int, *, exact: bool = True) -> bytes:
        result = struct.unpack_from('<I', response)[0]
        if result:
            raise ConnectorError('ADS_ERROR', f'TwinCAT returned ADS result 0x{result:04x}.')
        if len(response) < 8:
            raise ConnectorError('PROTOCOL', 'Missing ADS data length.')
        size = struct.unpack_from('<I', response, 4)[0]
        if size != len(response) - 8 or size > count or exact and size != count:
            raise ConnectorError('PROTOCOL', 'ADS data length did not match the request.')
        return response[8:]

    async def _read(self, group: int, offset: int, width: int, *, exact: bool = True) -> bytes:
        data = await self._exchange(_READ, struct.pack('<III', group, offset, width), width + 8)
        return self._data(data, width, exact=exact)

    async def _read_write(self, group: int, offset: int, width: int, query: bytes, *, exact: bool = True) -> bytes:
        if group not in {_INFO_BY_NAME, _SUM_READ}:
            raise ConnectorError('UNSUPPORTED', 'ADS ReadWrite is limited to symbol metadata and SumUp Read requests.')
        data = await self._exchange(_READ_WRITE, struct.pack('<IIII', group, offset, width, len(query)) + query, width + 8)
        return self._data(data, width, exact=exact)

    async def test_connection(self):
        started = time.monotonic()
        stage = 'REACH'
        try:
            async with asyncio.timeout(self.config.timeout_ms / 1000):
                async with self._lock:
                    await self._open()
                    stage = 'PROTOCOL'
                    for command, width in ((_READ_INFO, 24), (_READ_STATE, 8)):
                        response = await self._exchange(command, b'', width)
                        result = struct.unpack_from('<I', response)[0]
                        if result or len(response) != width:
                            raise ConnectorError('ADS_ERROR', f'TwinCAT state or identity request failed (0x{result:04x}).')
        except (ConnectorError, TimeoutError) as exc:
            await self.close()
            code = exc.code if isinstance(exc, ConnectorError) else 'TIMEOUT'
            return TestConnectionResult((TestStageResult(stage, 'FAILED', detail='TwinCAT route or session check failed.'),), error_code=code)
        return TestConnectionResult((TestStageResult('REACH', 'PASSED'), TestStageResult('PROTOCOL', 'PASSED', (time.monotonic() - started) * 1000), TestStageResult('AUTH', 'NOT_APPLICABLE')))

    async def _symbol(self, symbol: str):
        if symbol not in self._symbols:
            record = await self._read_write(_INFO_BY_NAME, 0, 4096, symbol.encode('ascii') + b'\0', exact=False)
            group, offset, size, data_type, name, _ = _entry(record)
            if name.casefold() != symbol.casefold():
                raise ConnectorError('PROTOCOL', 'ADS returned a different symbol than requested.')
            if len(self._symbols) >= 512:
                self._symbols.popitem(last=False)
            self._symbols[symbol] = group, offset, size, data_type
        self._symbols.move_to_end(symbol)
        return self._symbols[symbol]

    async def read_batch(self, fields, *, timeout_ms, job_source_config):
        del job_source_config
        results, reads = [], []
        async with asyncio.timeout(max(200, min(timeout_ms, 30000)) / 1000):
            async with self._lock:
                try:
                    await self._open()
                    if any(field_address(field).get('address_mode') == 'symbol' for field in fields):
                        try:
                            version = await self._read(_VERSION, 0, 1)
                        except ConnectorError as exc:
                            if exc.code != 'ADS_ERROR':
                                raise
                            version = None
                        if version is None or version != self._version:
                            self._symbols.clear()
                        self._version = version
                    for field in fields:
                        fid = str(field['id'])
                        checked = validate_address_patch('beckhoff_ads', None, field_address(field), data_type='')
                        addr = checked.address
                        native = str(addr.get('native_type') or 'unknown')
                        try:
                            if not checked.ok or addr.get('array_length', 1) != 1:
                                raise ConnectorError('ADDRESS', 'Use a scalar ADS symbol or an indexed array element.')
                            width = scalar_size(native, addr.get('string_length'))
                            if addr['address_mode'] == 'symbol':
                                group, offset, size, data_type = await self._symbol(addr['symbol'])
                                if size != width or data_type in _TYPES and _TYPES[data_type] != native:
                                    raise ConnectorError('TYPE', 'The configured scalar does not match the TwinCAT symbol metadata.')
                            else:
                                group, offset = addr['index_group'], addr['index_offset']
                            reads.append((fid, addr, group, offset, width))
                        except ConnectorError as exc:
                            if exc.code not in {'ADDRESS', 'TYPE', 'ADS_ERROR'}:
                                raise
                            results.append(ReadResult(fid, None, native, now_iso(), quality='BAD', error_code=exc.code))
                    for start in range(0, len(reads), 32):
                        block = reads[start:start + 32]
                        results.extend(await self._read_block(block))
                except BaseException:
                    await self._close()
                    raise
        return results

    async def _read_block(self, block):
        def decode(fid, addr, raw, error=None):
            native = addr['native_type']
            try:
                if error:
                    return ReadResult(fid, None, native, now_iso(), quality='BAD', error_code=error)
                value = decode_scalar(raw, native, byte_order='little', string_length=addr.get('string_length'))
                return ReadResult(fid, value, native, now_iso())
            except (ValueError, UnicodeError):
                return ReadResult(fid, None, native, now_iso(), quality='BAD', error_code='DECODE')

        if len(block) > 1:
            expected = 4 * len(block) + sum(row[4] for row in block)
            query = b''.join(struct.pack('<III', group, offset, width) for _, _, group, offset, width in block)
            try:
                data = await self._read_write(_SUM_READ, len(block), expected, query)
            except ConnectorError as exc:
                if exc.code != 'ADS_ERROR':
                    raise
            else:
                pos = 4 * len(block)
                out = []
                for i, (fid, addr, _, _, width) in enumerate(block):
                    code = struct.unpack_from('<I', data, 4 * i)[0]
                    out.append(decode(fid, addr, data[pos:pos + width], 'ADS_ERROR' if code else None))
                    pos += width
                return out
        out = []
        for fid, addr, group, offset, width in block:
            try:
                out.append(decode(fid, addr, await self._read(group, offset, width)))
            except ConnectorError as exc:
                if exc.code != 'ADS_ERROR':
                    raise
                out.append(decode(fid, addr, b'', exc.code))
        return out

    async def browse(self, *, prefix=None, limit=100):
        limit = min(500, max(1, limit))
        matches = []
        async with asyncio.timeout(self.config.timeout_ms / 1000):
            async with self._lock:
                try:
                    await self._open()
                    info = await self._read(_UPLOAD_INFO, 0, 32, exact=False)
                    if len(info) < 8:
                        raise ConnectorError('PROTOCOL', 'Missing ADS symbol upload size.')
                    count, size = struct.unpack_from('<II', info)
                    if size > _TABLE_CAP:
                        raise ConnectorError('ADS_BROWSE_LIMIT', 'TwinCAT symbol table exceeds the safe browse size; enter an exact symbol.')
                    if not count:
                        return BrowseResult(())
                    data = await self._read(_UPLOAD, 0, size)
                    pos = 0
                    for _ in range(count):
                        _, _, width, data_type, name, pos = _entry(data, pos)
                        if not prefix or name.casefold().startswith(prefix.casefold()):
                            if len(matches) == limit:
                                return BrowseResult(tuple(matches), truncated=True)
                            matches.append({'symbol': name, 'native_type': _TYPES.get(data_type), 'size': width})
                    return BrowseResult(tuple(matches))
                except BaseException:
                    await self._close()
                    raise
