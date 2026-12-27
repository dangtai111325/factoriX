import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { opcBundle, opcCertificateFingerprints, opcExpiry, opcFileError } from '../src/pages/05_Connections/opcProfile';

test('OPC material requires a complete bundle and secure upload, even on rotation', () => {
  const file = { size: 256 } as File;
  const files = { key: file, client: file, server: file };
  assert.match(opcFileError({}, false, true), /required/);
  assert.equal(opcFileError({}, true, false), '');
  assert.match(opcFileError({ key: file }, true, true), /required/);
  assert.match(opcFileError(files, false, false), /HTTPS/);
  assert.equal(opcFileError(files, false, true), '');
  assert.match(opcFileError({ ...files, key: { size: 8001 } as File }, true, true), /8,000/);
});

test('OPC expiry distinguishes expired and upcoming certificates at the 30 day boundary', () => {
  const expiry = '2026-03-31T00:00:00Z';
  assert.equal(opcExpiry(expiry, Date.parse('2026-02-28T23:59:59Z')).warning, false);
  assert.match(opcExpiry(expiry, Date.parse('2026-03-01T00:00:00Z')).text, /Renew/);
  assert.match(opcExpiry(expiry, Date.parse(expiry)).text, /expired/);
  assert.equal(opcExpiry('invalid').warning, true);
});

test('OPC fingerprints cover only public files and require explicit approval before reading the key', async () => {
  // Synthetic octets for browser behavior. The Python profile enforces real certificate validity.
  const client = new File([new Uint8Array([0, 18, 255, 241])], 'reader.der');
  const server = new File([new Uint8Array([1, 2, 3])], 'service.cer');
  let keyReads = 0;
  const key = {
    size: 3,
    arrayBuffer: async () => {
      keyReads += 1;
      return new Uint8Array([6, 7, 8]).buffer;
    },
  } as File;
  const files = { client, server, key };
  const digest = (bytes: number[]) => createHash('sha256').update(Buffer.from(bytes)).digest('hex');
  // HTTP localhost can be exposed as a secure context. The browser determines this flag.
  const pins = await opcCertificateFingerprints(files, true);
  assert.deepEqual(pins, { client_sha256: digest([0, 18, 255, 241]), server_sha256: digest([1, 2, 3]) });
  assert.deepEqual(await opcCertificateFingerprints({ client, server }, true), pins);
  assert.equal(keyReads, 0);
  await assert.rejects(opcCertificateFingerprints(files, false), /HTTPS/);
  await assert.rejects(opcCertificateFingerprints({ client }, true), /both public/);
  await assert.rejects(opcCertificateFingerprints({ ...files, server: new File([new Uint8Array(8001)], 'large.der') }, true), /8,000/);
  await assert.rejects(opcBundle(files, undefined, true), /confirm/);
  await assert.rejects(opcBundle(files, pins, false), /HTTPS/);
  const other = new File([new Uint8Array([3, 2, 1])], 'service.cer');
  await assert.rejects(opcBundle({ ...files, server: other }, pins, true), /changed/);
  await assert.rejects(opcBundle({ ...files, client: other }, pins, true), /changed/);
  assert.equal(keyReads, 0);
  const result = await opcBundle(files, pins, true);
  assert.equal(keyReads, 1);
  assert.deepEqual(JSON.parse(result.slice('fx-opcua-v1:'.length)), { client: 'ABL/8Q==', server: 'AQID', key: 'BgcI' });
});
