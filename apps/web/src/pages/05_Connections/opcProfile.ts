export const opcSlots = [
  ['client', 'Client application certificate'],
  ['server', 'Trusted server certificate'],
  ['key', 'Client private key (unencrypted PKCS#8)'],
] as const;

export type OpcFiles = Partial<Record<typeof opcSlots[number][0], File>>;
export type OpcMetadata = { expires: string; server_sha256: string; client_sha256: string };

export function opcExpiry(iso: string, now = Date.now()): { text: string; warning: boolean } {
  const until = Date.parse(iso);
  if (!Number.isFinite(until)) return { text: 'Unknown certificate expiry', warning: true };
  const warning = until - now <= 30 * 86400000;
  const label = until <= now ? 'Certificate expired' : warning ? 'Renew certificates by' : 'First expiry';
  return { text: label + ' · ' + new Date(until).toLocaleString(), warning };
}

export function opcFileError(files: OpcFiles, stored: boolean, secureContext: boolean): string {
  if (stored && !Object.keys(files).length) return '';
  if (!secureContext) return 'Open the HTTPS console before uploading private keys.';
  for (const [name, label] of opcSlots) {
    const file = files[name];
    if (!file || !file.size || file.size > 8000) return label + ' is required as a DER file (up to 8,000 bytes).';
  }
  return '';
}

export type OpcFingerprints = Pick<OpcMetadata, 'client_sha256' | 'server_sha256'>;

async function certificateData(files: OpcFiles, secureContext: boolean) {
  if (!secureContext || !globalThis.crypto?.subtle) {
    throw new Error('Open the HTTPS console to compare certificates before uploading.');
  }
  async function inspect(slot: 'client' | 'server') {
    const file = files[slot];
    if (!file?.size || file.size > 8000) throw new Error('Select both public DER certificates, up to 8,000 bytes each.');
    const data = await file.arrayBuffer();
    const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', data));
    return { bytes: new Uint8Array(data), fingerprint: Array.from(digest, x => x.toString(16).padStart(2, '0')).join('') };
  }
  const [client, server] = await Promise.all([inspect('client'), inspect('server')]);
  return { client, server, pins: { client_sha256: client.fingerprint, server_sha256: server.fingerprint } };
}

/** Only read the two public certificate slots. The device owner provides an independent reference. */
export async function opcCertificateFingerprints(files: OpcFiles, secureContext: boolean): Promise<OpcFingerprints> {
  return (await certificateData(files, secureContext)).pins;
}

export async function opcBundle(files: OpcFiles, accepted: OpcFingerprints | undefined, secureContext: boolean): Promise<string> {
  const error = opcFileError(files, false, secureContext);
  if (error) throw new Error(error);
  if (!accepted) throw new Error('Compare and confirm both certificate fingerprints before saving.');
  const { client, server, pins } = await certificateData(files, secureContext);
  if (pins.server_sha256 !== accepted.server_sha256 || pins.client_sha256 !== accepted.client_sha256) {
    throw new Error('A selected certificate changed. Select the files again and verify both fingerprints.');
  }
  // Read the key only on Save and send exactly the certificate bytes checked above.
  const key = new Uint8Array(await files.key!.arrayBuffer());
  const encode = (data: Uint8Array) => btoa(String.fromCharCode(...data));
  return 'fx-opcua-v1:' + JSON.stringify({ client: encode(client.bytes), key: encode(key), server: encode(server.bytes) });
}
