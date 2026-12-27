/**
 * Pure analytical & statistical math helpers for Universal Dashboard v2 widgets (§4, R1–R3).
 * Zero React, zero DOM, zero ECharts — directly unit-testable in Node.
 */
import type { HistoryData, HistoryPoint } from '../types';
import { medianInterval, numericPoints, type NumPoint } from './data';

// ------------------------------------------------------------------------------------------ OLS Regression

export interface LinearRegressionResult {
  slope: number;
  intercept: number;
  r2: number;
  predict: (x: number) => number;
}

export function linearRegression(xs: number[], ys: number[]): LinearRegressionResult | null {
  const n = Math.min(xs.length, ys.length);
  if (n < 2) return null;
  let sx = 0;
  let sy = 0;
  for (let i = 0; i < n; i++) {
    sx += xs[i];
    sy += ys[i];
  }
  const mx = sx / n;
  const my = sy / n;
  let num = 0;
  let denX = 0;
  let denY = 0;
  for (let i = 0; i < n; i++) {
    const dx = xs[i] - mx;
    const dy = ys[i] - my;
    num += dx * dy;
    denX += dx * dx;
    denY += dy * dy;
  }
  if (denX === 0) return null;
  const slope = num / denX;
  const intercept = my - slope * mx;
  const r2 = denY === 0 ? 1 : (num * num) / (denX * denY);
  return { slope, intercept, r2, predict: (x: number) => slope * x + intercept };
}

// ------------------------------------------------------------------------------------------ Quartiles & Boxplot

export interface BoxplotStats {
  min: number;
  q1: number;
  median: number;
  q3: number;
  max: number;
  whiskerLo: number;
  whiskerHi: number;
  outliers: number[];
  mean: number;
  std: number;
  count: number;
}

function quantileSorted(sorted: number[], q: number): number {
  const pos = (sorted.length - 1) * q;
  const lo = Math.floor(pos);
  const hi = Math.ceil(pos);
  return lo === hi ? sorted[lo] : sorted[lo] + (sorted[hi] - sorted[lo]) * (pos - lo);
}

export function computeBoxplot(values: number[]): BoxplotStats | null {
  const clean = values.filter((v) => typeof v === 'number' && Number.isFinite(v));
  if (clean.length < 3) return null;
  const sorted = clean.slice().sort((a, b) => a - b);
  const q1 = quantileSorted(sorted, 0.25);
  const median = quantileSorted(sorted, 0.5);
  const q3 = quantileSorted(sorted, 0.75);
  const iqr = q3 - q1;
  const fenceLo = q1 - 1.5 * iqr;
  const fenceHi = q3 + 1.5 * iqr;
  const inside = sorted.filter((v) => v >= fenceLo && v <= fenceHi);
  const outliers = sorted.filter((v) => v < fenceLo || v > fenceHi);
  const whiskerLo = inside.length ? inside[0] : sorted[0];
  const whiskerHi = inside.length ? inside[inside.length - 1] : sorted[sorted.length - 1];
  const mean = clean.reduce((a, b) => a + b, 0) / clean.length;
  const variance = clean.reduce((a, b) => a + (b - mean) ** 2, 0) / clean.length;
  return {
    min: sorted[0],
    q1,
    median,
    q3,
    max: sorted[sorted.length - 1],
    whiskerLo,
    whiskerHi,
    outliers,
    mean,
    std: Math.sqrt(variance),
    count: clean.length,
  };
}

// ------------------------------------------------------------------------------------------ Histogram, KDE & Normal PDF

export interface HistogramBin {
  x0: number;
  x1: number;
  center: number;
  count: number;
  density: number;
}

export function binHistogram(values: number[], numBins: number): HistogramBin[] {
  const clean = values.filter((v) => typeof v === 'number' && Number.isFinite(v));
  if (!clean.length) return [];
  const bins = Math.max(2, Math.min(80, Math.round(numBins)));
  let lo = Infinity;
  let hi = -Infinity;
  for (const v of clean) {
    if (v < lo) lo = v;
    if (v > hi) hi = v;
  }
  if (hi <= lo) {
    return [{ x0: lo - 0.5, x1: lo + 0.5, center: lo, count: clean.length, density: 1 }];
  }
  const width = (hi - lo) / bins;
  const counts = new Array<number>(bins).fill(0);
  for (const v of clean) {
    let idx = Math.floor((v - lo) / width);
    if (idx >= bins) idx = bins - 1;
    if (idx < 0) idx = 0;
    counts[idx]++;
  }
  const n = clean.length;
  return counts.map((c, i) => {
    const x0 = lo + i * width;
    const x1 = x0 + width;
    return { x0, x1, center: (x0 + x1) / 2, count: c, density: c / (n * width) };
  });
}

export function normalPDF(x: number, mean: number, std: number): number {
  if (!(std > 0)) return 0;
  const z = (x - mean) / std;
  return Math.exp(-0.5 * z * z) / (std * Math.sqrt(2 * Math.PI));
}

export function computeKDE(values: number[], points = 40): Array<[number, number]> {
  const clean = values.filter((v) => typeof v === 'number' && Number.isFinite(v));
  if (clean.length < 3) return [];
  const n = clean.length;
  const mean = clean.reduce((a, b) => a + b, 0) / n;
  const std = Math.sqrt(clean.reduce((a, b) => a + (b - mean) ** 2, 0) / n);
  if (!(std > 0)) return [];
  const bandwidth = 1.06 * std * Math.pow(n, -0.2);
  let lo = Infinity;
  let hi = -Infinity;
  for (const v of clean) {
    if (v < lo) lo = v;
    if (v > hi) hi = v;
  }
  const out: Array<[number, number]> = [];
  for (let i = 0; i < points; i++) {
    const x = lo + ((hi - lo) * i) / (points - 1);
    let acc = 0;
    for (const v of clean) {
      const u = (x - v) / bandwidth;
      acc += Math.exp(-0.5 * u * u) / Math.sqrt(2 * Math.PI);
    }
    out.push([x, acc / (n * bandwidth)]);
  }
  return out;
}

// ------------------------------------------------------------------------------------------ OHLC Aggregation

export interface OHLCCandle {
  ts: number;
  open: number;
  close: number;
  low: number;
  high: number;
  count: number;
}

export function computeOHLC(points: NumPoint[], bucketMs: number): OHLCCandle[] {
  if (!(bucketMs > 0)) return [];
  const buckets = new Map<number, OHLCCandle>();
  for (const p of points) {
    if (p.v === null) continue;
    const key = Math.floor(p.t / bucketMs) * bucketMs;
    const existing = buckets.get(key);
    if (!existing) {
      buckets.set(key, { ts: key, open: p.v, close: p.v, low: p.v, high: p.v, count: 1 });
    } else {
      existing.close = p.v;
      if (p.v < existing.low) existing.low = p.v;
      if (p.v > existing.high) existing.high = p.v;
      existing.count++;
    }
  }
  return Array.from(buckets.values()).sort((a, b) => a.ts - b.ts);
}

// ------------------------------------------------------------------------------------------ SPC & Capability (Western Electric + Cp/Cpk)

export interface SPCViolation {
  index: number;
  ts: number;
  value: number;
  rule: string;
}

export interface SPCResult {
  points: Array<{ ts: number; value: number }>;
  mean: number;
  sigma: number;
  mrBar: number;
  movingRanges: Array<[number, number]>;
  cl: number | null;
  ucl: number | null;
  lcl: number | null;
  useZones: boolean;
  zone1Upper: number | null;
  zone1Lower: number | null;
  zone2Upper: number | null;
  zone2Lower: number | null;
  violations: SPCViolation[];
  cp: number | null;
  cpk: number | null;
  pp: number | null;
  ppk: number | null;
  outOfSpecPct: number | null;
}

export interface ControlLimits {
  cl: number | null;
  ucl: number | null;
  lcl: number | null;
}

function usablePoints(points: HistoryPoint[]): points is Array<HistoryPoint & { v: number }> {
  return points.every((p, i) => !p.bucket && typeof p.v === 'number' && Number.isFinite(p.v)
    && p.q?.toUpperCase() === 'GOOD' && Number.isFinite(p.t) && (!i || p.t > points[i - 1].t));
}

/** A possible missing interval must not turn two non-neighbours into an ordinary moving range.
 * 1.5× is a conservative UI guard for periodic telemetry, not an SPC process limit. */
function hasSpacingGap(points: HistoryPoint[]): boolean {
  const interval = medianInterval(points.map((p) => p.t));
  return interval !== null && points.some((p, i) => i > 0 && p.t - points[i - 1].t > 1.5 * interval);
}

export function spcHistoryIssue(history: HistoryData | null | undefined): string | null {
  if (!history || history.status !== 'OK') return 'A complete history response is required.';
  if (history.downsampled || history.truncated || history.next_cursor || history.bucket_ms) {
    return 'Select a shorter range or increase Max points to get complete raw samples.';
  }
  if (!usablePoints(history.points)) return 'Choose consecutive GOOD numeric samples with distinct timestamps.';
  if (hasSpacingGap(history.points)) return 'Sample spacing exceeds 1.5× the median. Check for gaps in Historian.';
  return null;
}

function limitsValid({ cl, ucl, lcl }: ControlLimits): boolean {
  return [cl, ucl, lcl].every((x) => x === null || Number.isFinite(x)) && (ucl !== null || lcl !== null)
    && (ucl === null || lcl === null || lcl < ucl) && (cl === null || ucl === null || cl < ucl)
    && (cl === null || lcl === null || lcl < cl);
}

/** Absent limits means explicitly compute an exploratory baseline. A supplied bound is never
 * combined with an inferred opposite bound or center. Cp/Cpk still use the observed variation. */
export function computeSPC(
  points: NumPoint[],
  opts: { usl?: number | null; lsl?: number | null; controlLimits?: ControlLimits; checkRules?: boolean } = {},
): SPCResult | null {
  if (points.length < 5 || !usablePoints(points) || hasSpacingGap(points)) return null;
  if (opts.controlLimits && !limitsValid(opts.controlLimits)) return null;
  if (opts.lsl != null && opts.usl != null && opts.lsl >= opts.usl) return null;
  const valid = points;
  const n = valid.length;
  const mean = valid.reduce((a, p) => a + p.v, 0) / n;

  // Individual measurements, successive pairs (NIST e-Handbook §6.3.2.2).
  const movingRanges = valid.slice(1).map((p, i): [number, number] => [p.t, Math.abs(p.v - valid[i].v)]);
  const mrBar = movingRanges.reduce((sum, [, mr]) => sum + mr, 0) / (n - 1);
  const effSigma = mrBar / 1.128;
  const sigmaOverall = Math.sqrt(valid.reduce((a, p) => a + (p.v - mean) ** 2, 0) / (n - 1));
  const { cl, ucl, lcl } = opts.controlLimits ?? { cl: mean, ucl: mean + 3 * effSigma, lcl: mean - 3 * effSigma };
  if (![mean, effSigma, sigmaOverall, ucl ?? 0, lcl ?? 0].every(Number.isFinite)) return null;
  // Western Electric zones require a single meaningful 3σ distance on either side of CL.
  const useZones = cl !== null && ucl !== null && lcl !== null && ucl > lcl
    && Math.abs((ucl - cl) - (cl - lcl)) <= (ucl - lcl) * 1e-9;
  const zone = (multiplier: number) => useZones && cl !== null && ucl !== null
    ? cl + multiplier * ((ucl - cl) / 3) : null;
  const zone2Upper = zone(2), zone2Lower = zone(-2);
  const zone1Upper = zone(1), zone1Lower = zone(-1);

  const violations: SPCViolation[] = [];
  if (opts.checkRules !== false) {
    const flagged = new Map<number, string>();
    for (let i = 0; i < n; i++) {
      const v = valid[i].v;
      if ((ucl !== null && v > ucl) || (lcl !== null && v < lcl)) {
        flagged.set(i, useZones ? 'WE1: >3σ' : 'Outside supplied limits');
        continue;
      }
      if (cl === null || zone1Upper === null || zone1Lower === null || zone2Upper === null || zone2Lower === null) continue;
      // Rule 2: 2 of 3 beyond 2 sigma same side
      if (i >= 2) {
        const w = [valid[i - 2].v, valid[i - 1].v, v];
        if (w.filter((x) => x > zone2Upper).length >= 2 || w.filter((x) => x < zone2Lower).length >= 2) {
          flagged.set(i, 'WE2: 2/3 >2σ');
          continue;
        }
      }
      // Rule 3: 4 of 5 beyond 1 sigma same side
      if (i >= 4) {
        const w = [valid[i - 4].v, valid[i - 3].v, valid[i - 2].v, valid[i - 1].v, v];
        if (w.filter((x) => x > zone1Upper).length >= 4 || w.filter((x) => x < zone1Lower).length >= 4) {
          flagged.set(i, 'WE3: 4/5 >1σ');
          continue;
        }
      }
      // Rule 4: 8 consecutive points on one side of centerline
      if (i >= 7) {
        const slice = valid.slice(i - 7, i + 1);
        if (slice.every((x) => x.v > cl) || slice.every((x) => x.v < cl)) {
          flagged.set(i, 'WE4: 8 one side');
        }
      }
    }
    flagged.forEach((rule, idx) => {
      violations.push({ index: idx, ts: valid[idx].t, value: valid[idx].v, rule });
    });
  }

  let cp: number | null = null;
  let cpk: number | null = null;
  let pp: number | null = null;
  let ppk: number | null = null;
  let outOfSpecPct: number | null = null;

  const hasUsl = typeof opts.usl === 'number' && Number.isFinite(opts.usl);
  const hasLsl = typeof opts.lsl === 'number' && Number.isFinite(opts.lsl);
  if ((hasUsl || hasLsl) && effSigma > 0) {
    if (hasUsl && hasLsl && (opts.usl as number) > (opts.lsl as number)) {
      cp = ((opts.usl as number) - (opts.lsl as number)) / (6 * effSigma);
      pp = sigmaOverall > 0 ? ((opts.usl as number) - (opts.lsl as number)) / (6 * sigmaOverall) : null;
    }
    const cpu = hasUsl ? ((opts.usl as number) - mean) / (3 * effSigma) : Infinity;
    const cpl = hasLsl ? (mean - (opts.lsl as number)) / (3 * effSigma) : Infinity;
    cpk = Math.min(cpu, cpl);
    if (!Number.isFinite(cpk)) cpk = null;

    if (sigmaOverall > 0) {
      const ppu = hasUsl ? ((opts.usl as number) - mean) / (3 * sigmaOverall) : Infinity;
      const ppl = hasLsl ? (mean - (opts.lsl as number)) / (3 * sigmaOverall) : Infinity;
      ppk = Math.min(ppu, ppl);
      if (!Number.isFinite(ppk)) ppk = null;
    }
  }
  if (hasUsl || hasLsl) {
    const oos = valid.filter((p) => (hasUsl && p.v > (opts.usl as number)) || (hasLsl && p.v < (opts.lsl as number))).length;
    outOfSpecPct = (oos / n) * 100;
  }

  return {
    points: valid.map((p) => ({ ts: p.t, value: p.v })),
    mean,
    sigma: effSigma,
    mrBar,
    movingRanges,
    cl,
    useZones,
    ucl,
    lcl,
    zone1Upper,
    zone1Lower,
    zone2Upper,
    zone2Lower,
    violations,
    cp,
    cpk,
    pp,
    ppk,
    outOfSpecPct,
  };
}

// ------------------------------------------------------------------------------------------ FFT Frequency Spectrum

export interface FFTResult {
  uniform: boolean;
  size: number;
  sampleRateHz: number;
  nyquistHz: number;
  bins: Array<{ freqHz: number; magnitude: number }>;
  dominantPeaks: Array<{ freqHz: number; magnitude: number }>;
  reason?: string;
}

export interface FFTOptions {
  size?: number;
  window?: 'hann' | 'hamming' | 'rectangular';
  logScale?: boolean;
  sampleRateHz?: number | null;
  minHz?: number | null;
  maxHz?: number | null;
}

function unavailableFFT(reason: string): FFTResult {
  return { uniform: false, size: 0, sampleRateHz: 0, nyquistHz: 0, bins: [], dominantPeaks: [], reason };
}

/** Numeric Historian points are time-domain samples, never an implicit frequency axis. */
export function spectrumForHistory(
  history: HistoryData | null | undefined,
  opts: FFTOptions & { inputKind: 'waveform' | 'spectrum'; view: 'spectrum' | 'spectrogram' },
): FFTResult {
  if (opts.view !== 'spectrum') return unavailableFFT('A spectrogram needs multiple analysis windows. Select Spectrum.');
  if (opts.inputKind !== 'waveform') {
    return unavailableFFT('No explicit frequency bins in Historian. For raw time-domain readings select Waveform.');
  }
  if (!history || history.status !== 'OK') return unavailableFFT('A complete history response is required for FFT.');
  if (history.downsampled || history.truncated || history.next_cursor || history.bucket_ms) {
    return unavailableFFT('FFT needs raw samples. Shorten the time range or increase Max points.');
  }
  return computeFFT(numericPoints(history.points), opts);
}

/** Analyze the last contiguous power-of-two window. Never splice around a rejected observation. */
export function computeFFT(points: NumPoint[], opts: FFTOptions = {}): FFTResult {
  const requested = opts.size ?? 256;
  if (!Number.isInteger(requested) || requested < 16 || requested > 16384 || (requested & (requested - 1)) !== 0) {
    return unavailableFFT('Choose a power-of-two FFT size from 16 to 16384.');
  }
  if (points.length < 16) return unavailableFFT('Need at least 16 raw samples for spectral analysis.');
  let N = requested;
  while (N > points.length) N /= 2;
  const tail = points.slice(-N);
  const values: number[] = [];
  for (const point of tail) {
    if (point.v === null || !Number.isFinite(point.v) || point.q?.toUpperCase() !== 'GOOD') {
      return unavailableFFT('FFT needs contiguous GOOD numeric samples. Check gaps and quality in Historian.');
    }
    values.push(point.v);
  }

  // Estimate the interval on exactly the samples being transformed. Date.parse rounds to
  // milliseconds, so adjacent integer timestamps can differ by 1 ms at e.g. 64 Hz.
  const measured = (tail[N - 1].t - tail[0].t) / (N - 1);
  if (!(measured > 0) || !Number.isFinite(measured)) return unavailableFFT('Invalid sampling timestamps.');
  const rate = opts.sampleRateHz;
  if (rate != null && (!Number.isFinite(rate) || rate <= 0)) return unavailableFFT('Invalid sample rate.');
  const period = rate != null ? 1000 / rate : measured;
  // Permit timestamp quantization and small clock jitter, but never a missing interval.
  const tolerance = Math.min(period * 0.25, Math.max(1, period * 0.02));
  if (rate != null && Math.abs(measured - period) > Math.max(1 / (N - 1), period * 0.001)) {
    return unavailableFFT('Configured sample rate disagrees with the selected waveform timestamps.');
  }
  for (let i = 1; i < N; i++) {
    const dt = tail[i].t - tail[i - 1].t;
    const drift = tail[i].t - tail[0].t - i * measured;
    if (!Number.isFinite(dt) || dt <= 0 || Math.abs(dt - period) > tolerance || Math.abs(drift) > tolerance) {
      return unavailableFFT('Non-uniform sampling or a gap within the FFT window. Select a continuous raw interval.');
    }
  }

  const sampleRateHz = 1000 / period;
  const mean = values.reduce((a, v) => a + v, 0) / N;
  let windowSum = 0;
  const re = new Float64Array(N);
  const im = new Float64Array(N);
  const winKind = opts.window || 'hann';
  for (let i = 0; i < N; i++) {
    let w = 1;
    if (winKind === 'hann') w = 0.5 * (1 - Math.cos((2 * Math.PI * i) / (N - 1)));
    else if (winKind === 'hamming') w = 0.54 - 0.46 * Math.cos((2 * Math.PI * i) / (N - 1));
    windowSum += w;
    re[i] = (values[i] - mean) * w;
  }

  // Iterative radix-2 Cooley-Tukey FFT
  for (let i = 1, j = 0; i < N; i++) {
    let bit = N >> 1;
    for (; j & bit; bit >>= 1) j ^= bit;
    j ^= bit;
    if (i < j) {
      const tr = re[i];
      re[i] = re[j];
      re[j] = tr;
    }
  }
  for (let len = 2; len <= N; len <<= 1) {
    const ang = (-2 * Math.PI) / len;
    const wlenR = Math.cos(ang);
    const wlenI = Math.sin(ang);
    for (let i = 0; i < N; i += len) {
      let wR = 1;
      let wI = 0;
      for (let j = 0; j < len >> 1; j++) {
        const uR = re[i + j];
        const uI = im[i + j];
        const k = i + j + (len >> 1);
        const vR = re[k] * wR - im[k] * wI;
        const vI = re[k] * wI + im[k] * wR;
        re[i + j] = uR + vR;
        im[i + j] = uI + vI;
        re[k] = uR - vR;
        im[k] = uI - vI;
        const nextR = wR * wlenR - wI * wlenI;
        wI = wR * wlenI + wI * wlenR;
        wR = nextR;
      }
    }
  }

  const nyquistHz = sampleRateHz / 2;
  const bins: FFTResult['bins'] = [];
  for (let k = 1; k <= N / 2; k++) {
    const freqHz = (k * sampleRateHz) / N;
    if (freqHz < (opts.minHz ?? 0) || freqHz > (opts.maxHz ?? nyquistHz)) continue;
    // Remove the window's coherent gain. The Nyquist bin has no negative-frequency partner.
    const mag = ((k === N / 2 ? 1 : 2) * Math.hypot(re[k], im[k])) / windowSum;
    if (!Number.isFinite(mag)) return unavailableFFT('Amplitude is outside the numeric range.');
    bins.push({ freqHz, magnitude: opts.logScale ? 20 * Math.log10(Math.max(mag, 1e-6)) : mag });
  }
  if (!bins.length) return unavailableFFT('No bins in this frequency range. Check FFT size and Nyquist limit.');
  // Roundoff can produce tiny local maxima on a pure tone. This relative
  // guard is for peak markers only, never for the reported amplitudes.
  const scale = values.reduce((peak, value) => Math.max(peak, Math.abs(value - mean)), 0);
  const roundoff = N * Number.EPSILON * scale;
  const markerFloor = opts.logScale ? 20 * Math.log10(Math.max(roundoff, 1e-6)) : roundoff;
  const dominantPeaks = bins
    .filter((b, i) => b.magnitude > markerFloor &&
      (!i || bins[i - 1].magnitude < b.magnitude) && (i + 1 === bins.length || bins[i + 1].magnitude <= b.magnitude))
    .sort((a, b) => b.magnitude - a.magnitude)
    .slice(0, 3);

  return { uniform: true, size: N, sampleRateHz, nyquistHz, bins, dominantPeaks };
}

// ------------------------------------------------------------------------------------------ Pareto & Matrix Bins

export interface ParetoItem {
  label: string;
  value: number;
  cumPct: number;
  color: string;
}

export function computePareto(
  items: Array<{ label: string; value: number; color: string }>,
  maxCategories = Infinity,
  groupColor?: string,
): ParetoItem[] {
  const sorted = items.filter((i) => i.value > 0).sort((a, b) => b.value - a.value);
  const total = sorted.reduce((acc, i) => acc + i.value, 0);
  if (!(total > 0 && Number.isFinite(total))) return [];
  const limit = Math.max(1, Math.floor(maxCategories));
  const group = groupColor !== undefined && sorted.length > limit;
  const visible = sorted.slice(0, group ? limit - 1 : limit);
  if (group) {
    const tail = sorted.slice(limit - 1);
    const value = tail.reduce((acc, i) => acc + i.value, 0);
    let label = `Other (${tail.length})`;
    while (visible.some(i => i.label === label)) label += ' *';
    visible.push({ label, value, color: groupColor });
  }
  let running = 0;
  return visible.map((it, i) => {
    running += it.value;
    const complete = i === visible.length - 1 && (group || sorted.length <= limit);
    return { ...it, cumPct: complete ? 100 : (running / total) * 100 };
  });
}

export function pointInPolygon(x: number, y: number, poly: Array<[number, number]>): boolean {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const xi = poly[i][0];
    const yi = poly[i][1];
    const xj = poly[j][0];
    const yj = poly[j][1];
    const intersect = yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi || 1e-12) + xi;
    if (intersect) inside = !inside;
  }
  return inside;
}
