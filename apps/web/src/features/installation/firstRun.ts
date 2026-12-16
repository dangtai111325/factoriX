const pattern = /^#first-run=(v1\.([1-9][0-9]{0,10})\.[0-9a-f]{32}\.[0-9a-f]{64})$/;
let handoff: { proof: string; issued: number } | undefined;

export function clearFirstRunHandoff() {
  handoff = undefined;
}

export function loadFirstRunHandoff() {
  if (window.location.pathname !== '/setup' || !window.location.hash.startsWith('#first-run=')) return;
  const match = pattern.exec(window.location.hash);
  window.history.replaceState(window.history.state, '', window.location.pathname + window.location.search);
  if (match) handoff = { proof: match[1], issued: Number(match[2]) };
  window.addEventListener('pagehide', clearFirstRunHandoff, { once: true });
}

export function firstRunHeader(): string | undefined {
  if (handoff) {
    const age = Math.floor(Date.now() / 1000) - handoff.issued;
    if (window.location.pathname !== '/setup' || age < -30 || age > 900) clearFirstRunHandoff();
  }
  return handoff?.proof;
}
