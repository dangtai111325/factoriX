import React, { useState } from 'react';
import { CheckCircle2, Loader2, ShieldCheck } from 'lucide-react';
import { Button } from '../../components/common/Button';
import { ModalPortal } from '../../components/modals/ModalPortal';
import { useApp } from '../../store/AppContext';
import { useInstallation } from '../../features/installation';
import {
  attachOrMoveMount,
  pairEdge,
  probeEdge,
  type ProbeEdgeResponse,
} from '../../features/edge';
import { translateApiError } from '../../utils/apiErrors';
import { notifyCatalogChanged } from '../../lib/catalogSync';

interface AddEdgeDialogProps {
  open: boolean;
  onClose: () => void;
  onPaired: () => Promise<void>;
}

export const AddEdgeDialog: React.FC<AddEdgeDialogProps> = ({ open, onClose, onPaired }) => {
  const { resources } = useApp();
  const { profile } = useInstallation();

  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [label, setLabel] = useState('');
  const [host, setHost] = useState('');
  const [port, setPort] = useState('8080');
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [centerUrl, setCenterUrl] = useState(profile?.advertised_endpoint || '');

  const [probing, setProbing] = useState(false);
  const [probeResult, setProbeResult] = useState<ProbeEdgeResponse | null>(null);
  const [fingerprintConfirmed, setFingerprintConfirmed] = useState(false);
  const [pairingCode, setPairingCode] = useState('');

  const [pairing, setPairing] = useState(false);
  const [pairedFleetId, setPairedFleetId] = useState<string | null>(null);
  const [mountParentId, setMountParentId] = useState<string>('');
  const [mountAlias, setMountAlias] = useState('');
  const [mounting, setMounting] = useState(false);

  const [error, setError] = useState<string | null>(null);

  if (!open) return null;

  const handleProbe = async () => {
    setError(null);
    setProbeResult(null);
    setFingerprintConfirmed(false);
    const raw = host.trim();
    const colonIdx = raw.lastIndexOf(':');
    const parsedHost = colonIdx > 0 && !raw.includes(']') ? raw.slice(0, colonIdx) : raw;
    const parsedPort = colonIdx > 0 && !raw.includes(']') ? Number(raw.slice(colonIdx + 1)) || Number(port) || 8080 : Number(port) || 8080;
    setProbing(true);
    try {
      const res = await probeEdge(parsedHost, parsedPort);
      setProbeResult(res);
      if (!label.trim() && res.peer.display_name) {
        setLabel(res.peer.display_name);
      }
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Probe failed.');
    } finally {
      setProbing(false);
    }
  };

  const handlePair = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!probeResult || !fingerprintConfirmed) return;
    setError(null);
    setPairing(true);
    const raw = host.trim();
    const colonIdx = raw.lastIndexOf(':');
    const parsedHost = colonIdx > 0 && !raw.includes(']') ? raw.slice(0, colonIdx) : raw;
    let tlsPort = Number(port) === 8080 ? 8443 : Number(port) || 8443;
    try {
      const epUrl = new URL(probeResult.endpoint);
      if (epUrl.port) tlsPort = Number(epUrl.port);
    } catch {
      // keep fallback tlsPort
    }
    try {
      const res = await pairEdge({
        label: label.trim() || probeResult.peer.display_name,
        host: parsedHost,
        port: tlsPort,
        expected_fingerprint: probeResult.tls_fingerprint,
        pairing_code: pairingCode.trim(),
        center_url: centerUrl.trim() || null,
      });
      setPairedFleetId(res.fleet_installation_id);
      notifyCatalogChanged('edge');
      await onPaired();
      setStep(3);
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Pairing failed.');
    } finally {
      setPairing(false);
    }
  };

  const handleAttach = async () => {
    if (!pairedFleetId) {
      onClose();
      return;
    }
    setMounting(true);
    setError(null);
    try {
      await attachOrMoveMount(pairedFleetId, {
        center_parent_id: mountParentId || null,
        alias: mountAlias.trim() || null,
      });
      notifyCatalogChanged('edge');
      await onPaired();
      onClose();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Mount failed.');
    } finally {
      setMounting(false);
    }
  };

  return (
    <ModalPortal>
      <div className="fixed inset-0 z-50 bg-[#0B2545]/40 backdrop-blur-[1px] flex items-center justify-center p-4" role="dialog" aria-modal="true">
      <div className="bg-white rounded-2xl border border-[#E3EAF3] p-6 w-full max-w-xl shadow-xl space-y-4 max-h-[90vh] overflow-y-auto">
        <div className="flex items-center justify-between">
          <h2 className="text-[18px] font-bold text-[#111B37]">
            Add Edge Installation · Step {step} of 3
          </h2>
          <button type="button" onClick={onClose} className="text-xs font-semibold text-[#657794] hover:text-[#111B37]">
            Close
          </button>
        </div>

        {error && (
          <div role="alert" className="rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-[12px] text-red-700">
            {error}
          </div>
        )}

        {step === 1 && (
          <div className="space-y-3">
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="block text-[12px] font-semibold text-[#334568] mb-1">Edge address (IP:port or host)</label>
                <input
                  value={host}
                  onChange={(e) => {
                    setHost(e.target.value);
                    setProbeResult(null);
                  }}
                  placeholder="192.168.1.101:8080"
                  className="fx-input w-full"
                />
              </div>
              <div>
                <label className="block text-[12px] font-semibold text-[#334568] mb-1">Edge name</label>
                <input
                  value={label}
                  onChange={(e) => setLabel(e.target.value)}
                  placeholder="e.g. Site A"
                  className="fx-input w-full"
                  maxLength={100}
                />
              </div>
            </div>

            <div>
              <button
                type="button"
                onClick={() => setShowAdvanced((v) => !v)}
                className="text-[12px] font-semibold text-[#0B2545] hover:underline"
              >
                {showAdvanced ? 'Hide Advanced Settings' : 'Advanced Settings (TLS Port & Center URL)'}
              </button>
              {showAdvanced && (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-2 p-3 rounded-xl border border-[#E3EAF3] bg-[#F8FAFC]">
                  <div>
                    <label className="block text-[11px] font-semibold text-[#334568] mb-1">Discovery / TLS Port</label>
                    <input
                      type="number"
                      value={port}
                      onChange={(e) => {
                        setPort(e.target.value);
                        setProbeResult(null);
                      }}
                      min={1}
                      max={65535}
                      className="fx-input w-full"
                    />
                  </div>
                  <div>
                    <label className="block text-[11px] font-semibold text-[#334568] mb-1">Center reachable HTTPS URL</label>
                    <input
                      value={centerUrl}
                      onChange={(e) => setCenterUrl(e.target.value)}
                      placeholder="https://center.lan:8443"
                      className="fx-input w-full"
                    />
                  </div>
                </div>
              )}
            </div>

            <div className="flex items-center gap-3 pt-1">
              <Button variant="secondary" onClick={() => void handleProbe()} disabled={probing || !host.trim()}>
                {probing ? 'Testing…' : 'Test Connection'}
              </Button>
            </div>

            {probeResult && (
              <div className="rounded-xl border border-emerald-200 bg-emerald-50/60 p-3.5 space-y-2 text-[12px]">
                <div className="font-semibold text-emerald-800 flex items-center gap-1.5">
                  <ShieldCheck className="w-4 h-4" /> Discovered Edge: {probeResult.peer.display_name}
                </div>
                <ul className="space-y-1 text-[#334568]">
                  {probeResult.stages.map((s) => (
                    <li key={s.stage} className="flex items-center gap-1.5">
                      <CheckCircle2 className={`w-3.5 h-3.5 ${s.ok ? 'text-emerald-600' : 'text-amber-600'}`} />
                      <span className="capitalize font-medium">{s.stage}:</span> {s.detail}
                    </li>
                  ))}
                </ul>
                <div className="pt-1">
                  <div className="font-semibold text-[#334568]">Observed SHA-256 Fingerprint:</div>
                  <code className="block font-mono text-[11px] text-[#111B37] break-all">{probeResult.tls_fingerprint}</code>
                </div>
              </div>
            )}

            <div className="flex justify-end gap-2 pt-2">
              <Button variant="secondary" onClick={onClose}>Cancel</Button>
              <Button
                variant="primary"
                disabled={!probeResult || !probeResult.peer.pairing_available || !centerUrl.trim()}
                onClick={() => setStep(2)}
              >
                Continue to Trust Verification
              </Button>
            </div>
          </div>
        )}

        {step === 2 && probeResult && (
          <form onSubmit={(e) => void handlePair(e)} className="space-y-4">
            <div className="rounded-xl border border-[#E3EAF3] bg-[#F8FAFC] p-3.5 text-[12px] space-y-2">
              <div className="font-semibold text-[#111B37]">Edge Fingerprint</div>
              <code className="block font-mono text-[11px] break-all text-[#334568]">{probeResult.tls_fingerprint}</code>
              <label className="flex items-center gap-2 pt-1 cursor-pointer font-medium text-[#111B37]">
                <input
                  type="checkbox"
                  checked={fingerprintConfirmed}
                  onChange={(e) => setFingerprintConfirmed(e.target.checked)}
                />
                I verified this SHA-256 fingerprint matches the Edge Center Connection screen.
              </label>
            </div>

            <div>
              <label className="block text-[12px] font-semibold text-[#334568] mb-1">Pairing code from Edge</label>
              <input
                type="password"
                value={pairingCode}
                onChange={(e) => setPairingCode(e.target.value)}
                placeholder="Paste pairing code"
                className="fx-input w-full font-mono"
                required
              />
            </div>

            <div className="flex justify-between pt-2">
              <Button variant="secondary" type="button" onClick={() => setStep(1)} disabled={pairing}>Back</Button>
              <Button variant="primary" type="submit" disabled={pairing || !fingerprintConfirmed || !pairingCode.trim()}>
                {pairing ? (
                  <>
                    <Loader2 className="w-4 h-4 animate-spin" /> Pairing…
                  </>
                ) : (
                  'Connect Edge'
                )}
              </Button>
            </div>
          </form>
        )}

        {step === 3 && (
          <div className="space-y-4">
            <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3.5 text-[13px] text-emerald-800">
              Edge paired cleanly and initial catalog pushed! Optionally mount its hierarchy into your enterprise asset hierarchy now.
            </div>
            <div>
              <label className="block text-[12px] font-semibold text-[#334568] mb-1">Center parent resource (optional root)</label>
              <select
                value={mountParentId}
                onChange={(e) => setMountParentId(e.target.value)}
                className="fx-input w-full"
              >
                <option value="">Attach at virtual root (or select Enterprise/Site)</option>
                {resources.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name} ({r.code})
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-[12px] font-semibold text-[#334568] mb-1">Center mount alias (optional)</label>
              <input
                value={mountAlias}
                onChange={(e) => setMountAlias(e.target.value)}
                placeholder="e.g. Plant-01 Edge"
                className="fx-input w-full"
              />
            </div>
            <div className="flex justify-end gap-2">
              <Button variant="secondary" onClick={onClose}>Attach later</Button>
              <Button variant="primary" onClick={() => void handleAttach()} disabled={mounting}>
                {mounting ? 'Attaching…' : 'Attach & Finish'}
              </Button>
            </div>
          </div>
        )}
      </div>
      </div>
    </ModalPortal>
  );
};
