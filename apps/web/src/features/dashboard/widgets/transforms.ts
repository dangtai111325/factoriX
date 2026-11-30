/**
 * Pure analytical & statistical math helpers for Universal Dashboard v2 widgets (§4, R1–R3).
 * Zero React, zero DOM, zero ECharts — directly unit-testable in Node.
 */
import type { NumPoint } from './data';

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
  ucl: number;
  lcl: number;
  zone1Upper: number;
  zone1Lower: number;
  zone2Upper: number;
  zone2Lower: number;
  violations: SPCViolation[];
  cp: number | null;
  cpk: number | null;
  pp: number | null;
  ppk: number | null;
  outOfSpecPct: number | null;
}

export function computeSPC(
  points: NumPoint[],
  opts: { usl?: number | null; lsl?: number | null; subgroupSize?: number; checkRules?: boolean } = {},
): SPCResult | null {
  const valid = points.filter((p): p is { t: number; v: number; q: string | null } => p.v !== null);
  if (valid.length < 5) return null;
  const n = valid.length;
  const mean = valid.reduce((a, p) => a + p.v, 0) / n;

  // Individual / Moving Range (I-MR) or subgroup X-bar estimation
  let mrSum = 0;
  for (let i = 1; i < n; i++) mrSum += Math.abs(valid[i].v - valid[i - 1].v);
  const mrBar = mrSum / Math.max(1, n - 1);
  // d2 for n=2 is 1.128
  const sigmaWithin = mrBar > 0 ? mrBar / 1.128 : Math.sqrt(valid.reduce((a, p) => a + (p.v - mean) ** 2, 0) / n);
  const sigmaOverall = Math.sqrt(valid.reduce((a, p) => a + (p.v - mean) ** 2, 0) / Math.max(1, n - 1));
  const effSigma = sigmaWithin > 0 ? sigmaWithin : sigmaOverall;

  const ucl = mean + 3 * effSigma;
  const lcl = mean - 3 * effSigma;
  const zone2Upper = mean + 2 * effSigma;
  const zone2Lower = mean - 2 * effSigma;
  const zone1Upper = mean + effSigma;
  const zone1Lower = mean - effSigma;

  const violations: SPCViolation[] = [];
  if (opts.checkRules !== false && effSigma > 0) {
    const flagged = new Map<number, string>();
    for (let i = 0; i < n; i++) {
      const v = valid[i].v;
      // Rule 1: Beyond 3 sigma
      if (v > ucl || v < lcl) {
        flagged.set(i, 'WE1: >3σ');
        continue;
      }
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
        if (slice.every((x) => x.v > mean) || slice.every((x) => x.v < mean)) {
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

    const oos = valid.filter((p) => (hasUsl && p.v > (opts.usl as number)) || (hasLsl && p.v < (opts.lsl as number))).length;
    outOfSpecPct = (oos / n) * 100;
  }

  return {
    points: valid.map((p) => ({ ts: p.t, value: p.v })),
    mean,
    sigma: effSigma,
    mrBar,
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
  sampleRateHz: number;
  nyquistHz: number;
  bins: Array<{ freqHz: number; magnitude: number }>;
  dominantPeaks: Array<{ freqHz: number; magnitude: number }>;
  reason?: string;
}

export function computeFFT(
  points: NumPoint[],
  opts: { size?: number; window?: 'hann' | 'hamming' | 'rectangular'; logScale?: boolean } = {},
): FFTResult | null {
  const valid = points.filter((p): p is { t: number; v: number; q: string | null } => p.v !== null);
  if (valid.length < 16) {
    return { uniform: false, sampleRateHz: 0, nyquistHz: 0, bins: [], dominantPeaks: [], reason: 'Need at least 16 numeric points for spectral analysis' };
  }

  // Check cadence uniformity
  const dts: number[] = [];
  for (let i = 1; i < valid.length; i++) {
    const dt = valid[i].t - valid[i - 1].t;
    if (dt > 0) dts.push(dt);
  }
  if (!dts.length) {
    return { uniform: false, sampleRateHz: 0, nyquistHz: 0, bins: [], dominantPeaks: [], reason: 'Timestamps are non-increasing' };
  }
  dts.sort((a, b) => a - b);
  const medianDt = dts[dts.length >> 1];
  const p95Dt = dts[Math.min(dts.length - 1, Math.floor(dts.length * 0.95))];
  if (p95Dt > medianDt * 4) {
    return {
      uniform: false,
      sampleRateHz: 1000 / medianDt,
      nyquistHz: 500 / medianDt,
      bins: [],
      dominantPeaks: [],
      reason: `Non-uniform sampling (median ${Math.round(medianDt)}ms, p95 ${Math.round(p95Dt)}ms) — raw uniform cadence required`,
    };
  }

  const reqSize = opts.size && opts.size >= 32 ? opts.size : 256;
  // Nearest power of 2 <= valid.length (min 16)
  let N = 16;
  while (N * 2 <= Math.min(reqSize, valid.length, 2048)) N *= 2;
  const tail = valid.slice(valid.length - N);
  const mean = tail.reduce((a, p) => a + p.v, 0) / N;

  const re = new Float64Array(N);
  const im = new Float64Array(N);
  const winKind = opts.window || 'hann';
  for (let i = 0; i < N; i++) {
    let w = 1;
    if (winKind === 'hann') w = 0.5 * (1 - Math.cos((2 * Math.PI * i) / (N - 1)));
    else if (winKind === 'hamming') w = 0.54 - 0.46 * Math.cos((2 * Math.PI * i) / (N - 1));
    re[i] = (tail[i].v - mean) * w;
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

  const sampleRateHz = 1000 / medianDt;
  const nyquistHz = sampleRateHz / 2;
  const bins: Array<{ freqHz: number; magnitude: number }> = [];
  for (let k = 1; k < N >> 1; k++) {
    const mag = (2 * Math.hypot(re[k], im[k])) / N;
    bins.push({
      freqHz: (k * sampleRateHz) / N,
      magnitude: opts.logScale ? 20 * Math.log10(Math.max(mag, 1e-6)) : mag,
    });
  }
  const dominantPeaks = bins
    .slice()
    .sort((a, b) => b.magnitude - a.magnitude)
    .slice(0, 3);

  return { uniform: true, sampleRateHz, nyquistHz, bins, dominantPeaks };
}

// ------------------------------------------------------------------------------------------ Pareto & Matrix Bins

export interface ParetoItem {
  label: string;
  value: number;
  cumPct: number;
  color: string;
}

export function computePareto(items: Array<{ label: string; value: number; color: string }>): ParetoItem[] {
  const sorted = items.filter((i) => i.value > 0).sort((a, b) => b.value - a.value);
  const total = sorted.reduce((acc, i) => acc + i.value, 0);
  if (!(total > 0)) return [];
  let running = 0;
  return sorted.map((it) => {
    running += it.value;
    return { ...it, cumPct: (running / total) * 100 };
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
