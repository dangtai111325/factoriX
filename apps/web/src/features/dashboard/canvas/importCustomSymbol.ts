/**
 * Import a dashboard-scoped custom symbol from a PNG or a static SVG.
 *
 * The only thing that ever leaves the browser is a bounded `data:image/png;base64,…`. Every input is decoded
 * through a data URL + `Image` (permitted by CSP) and re-encoded on a
 * canvas, which drops ancillary chunks and metadata. SVG markup is parsed in an inert document, reduced to an
 * allow-listed static subset and re-serialised from the parsed tree — the original text is never injected into
 * the page, and no external reference, script, style or filter is carried over.
 */
import type { CustomSymbolDef } from '../types';

export const MAX_CUSTOM_SYMBOL_FILE_BYTES = 1024 * 1024;
export const MAX_CUSTOM_SYMBOL_SOURCE_PX = 4096;
export const MAX_CUSTOM_SYMBOL_PX = 512;
export const MAX_CUSTOM_SYMBOL_CHARS = 400_000;
const MAX_SVG_NODES = 2_000;
const MAX_SVG_CHARS = 1024 * 1024;
const SVG_NS = 'http://www.w3.org/2000/svg';

export class CustomSymbolError extends Error {}

export interface ImportedSymbolImage {
  image_data: string;
  width: number;
  height: number;
}

const PNG_SIGNATURE = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];

function fail(message: string): never {
  throw new CustomSymbolError(message);
}

function readUint32(bytes: Uint8Array, offset: number): number {
  return ((bytes[offset] << 24) | (bytes[offset + 1] << 16) | (bytes[offset + 2] << 8) | bytes[offset + 3]) >>> 0;
}

const SVG_ELEMENTS = new Set([
  'svg', 'g', 'rect', 'circle', 'ellipse', 'line', 'polyline', 'polygon', 'path', 'title', 'desc', 'text', 'tspan',
]);
const SVG_ATTRS = new Set([
  'xmlns', 'version', 'viewBox', 'preserveAspectRatio', 'width', 'height',
  'transform', 'd', 'points', 'x', 'y', 'x1', 'y1', 'x2', 'y2', 'cx', 'cy', 'r', 'rx', 'ry',
  'fill', 'fill-opacity', 'fill-rule', 'stroke', 'stroke-width', 'stroke-opacity', 'stroke-linecap',
  'stroke-linejoin', 'stroke-dasharray', 'stroke-miterlimit', 'opacity', 'clip-rule',
  'font-size', 'font-family', 'font-weight', 'text-anchor', 'dominant-baseline', 'dx', 'dy',
]);
const EXTERNAL_VALUE = /url\(|href|javascript:|https?:|data:|@import|expression\(/;

function sanitizeSvg(markup: string): { svg: string; width: number; height: number } {
  // A leading XML declaration is harmless once removed; any other processing instruction is not.
  const body = markup.replace(/^\s*<\?xml[^>]*\?>/i, '');
  if (/<!(doctype|entity)/i.test(body) || body.includes('<?')) {
    fail('SVG has a DOCTYPE, entity or processing instruction; export a plain static SVG.');
  }
  if (typeof DOMParser === 'undefined' || typeof XMLSerializer === 'undefined') {
    fail('This browser cannot read SVG; upload a transparent PNG instead.');
  }
  const parsed = new DOMParser().parseFromString(body, 'image/svg+xml');
  if (parsed.getElementsByTagName('parsererror').length) fail('SVG is not well-formed XML.');
  const root = parsed.documentElement;
  if (!root || root.localName !== 'svg') fail('The file has no SVG root element.');

  const stack: Element[] = [root];
  let nodes = 0;
  while (stack.length) {
    const el = stack.pop() as Element;
    if (++nodes > MAX_SVG_NODES) fail(`SVG is too complex (more than ${MAX_SVG_NODES} nodes).`);
    if (el.namespaceURI !== SVG_NS) fail(`SVG element <${el.localName}> is outside the SVG namespace.`);
    if (!SVG_ELEMENTS.has(el.localName)) fail(`SVG element <${el.localName}> is not supported in a static symbol.`);
    for (const attr of Array.from(el.attributes)) {
      const name = attr.name;
      if (name.startsWith('xmlns:') || name === 'xmlns') continue;
      if (!SVG_ATTRS.has(name)) fail(`SVG attribute "${name}" is not supported in a static symbol.`);
      const normalized = attr.value.replace(/[\s\u0000-\u001f]+/g, '').toLowerCase();
      if (EXTERNAL_VALUE.test(normalized)) fail('SVG references an external or embedded resource, which is not allowed.');
    }
    for (const child of Array.from(el.children)) stack.push(child);
  }

  const viewBox = (root.getAttribute('viewBox') || '').trim().split(/[\s,]+/).map(Number);
  const vbValid = viewBox.length === 4 && viewBox.every((n) => Number.isFinite(n)) && viewBox[2] > 0 && viewBox[3] > 0;
  const num = (v: string | null, fallback: number) => {
    const n = Number(v);
    return Number.isFinite(n) && n > 0 ? n : fallback;
  };
  let width = num(root.getAttribute('width'), vbValid ? viewBox[2] : 0);
  let height = num(root.getAttribute('height'), vbValid ? viewBox[3] : 0);
  if (!width || !height) fail('SVG needs a positive width/height or viewBox.');
  const longest = Math.max(width, height);
  if (longest > MAX_CUSTOM_SYMBOL_SOURCE_PX) {
    const scale = MAX_CUSTOM_SYMBOL_SOURCE_PX / longest;
    width = Math.round(width * scale);
    height = Math.round(height * scale);
  }
  width = Math.max(1, Math.round(width));
  height = Math.max(1, Math.round(height));
  // Pin the serialised root to the clamped size so the browser never decodes a huge intrinsic surface.
  root.setAttribute('width', String(width));
  root.setAttribute('height', String(height));
  const svg = new XMLSerializer().serializeToString(root);
  if (svg.length > MAX_SVG_CHARS) fail('The SVG is too large to rasterize; simplify it or use a PNG.');
  return { svg, width, height };
}

function readImageDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    const onFailure = () => reject(new CustomSymbolError('The image could not be read.'));
    reader.onerror = onFailure;
    reader.onabort = onFailure;
    reader.onload = () => {
      if (typeof reader.result === 'string') resolve(reader.result);
      else onFailure();
    };
    reader.readAsDataURL(blob);
  });
}

function loadImage(src: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new CustomSymbolError('The image could not be decoded.'));
    img.src = src;
  });
}

function encode(img: HTMLImageElement, width: number, height: number): string {
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext('2d');
  if (!ctx) fail('This browser cannot rasterize the symbol.');
  ctx.clearRect(0, 0, width, height);
  ctx.drawImage(img, 0, 0, width, height);
  return canvas.toDataURL('image/png');
}

/** Decode through the browser and re-encode; shrink further while the encoded PNG exceeds the storage cap. */
async function rasterize(source: string, width: number, height: number): Promise<ImportedSymbolImage> {
  const img = await loadImage(source);
  let scale = Math.min(1, MAX_CUSTOM_SYMBOL_PX / Math.max(width, height));
  for (let attempt = 0; attempt < 8; attempt += 1) {
    const targetW = Math.max(1, Math.round(width * scale));
    const targetH = Math.max(1, Math.round(height * scale));
    const image_data = encode(img, targetW, targetH);
    if (image_data.length <= MAX_CUSTOM_SYMBOL_CHARS) return { image_data, width: targetW, height: targetH };
    if (Math.max(targetW, targetH) <= 16) break;
    scale *= 0.7;
  }
  return fail('The symbol is too detailed to store; simplify it or use a smaller PNG.');
}

async function fromPng(file: File): Promise<ImportedSymbolImage> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  // Signature (8) + IHDR length (4) + type (4) + 13 data bytes + CRC (4) = 33.
  if (bytes.length < 33 || PNG_SIGNATURE.some((b, i) => bytes[i] !== b)) fail('The file is not a PNG.');
  if (readUint32(bytes, 8) !== 13 || String.fromCharCode(bytes[12], bytes[13], bytes[14], bytes[15]) !== 'IHDR') {
    fail('The PNG header is malformed.');
  }
  const width = readUint32(bytes, 16);
  const height = readUint32(bytes, 20);
  if (!width || !height) fail('The PNG has no usable dimensions.');
  if (width > MAX_CUSTOM_SYMBOL_SOURCE_PX || height > MAX_CUSTOM_SYMBOL_SOURCE_PX) {
    fail(`PNG is larger than ${MAX_CUSTOM_SYMBOL_SOURCE_PX} px per side.`);
  }
  const url = await readImageDataUrl(new Blob([bytes], { type: 'image/png' }));
  return rasterize(url, width, height);
}

async function fromSvg(text: string): Promise<ImportedSymbolImage> {
  const { svg, width, height } = sanitizeSvg(text);
  const url = await readImageDataUrl(new Blob([svg], { type: 'image/svg+xml' }));
  return rasterize(url, width, height);
}

/** Read a user-selected file into a storable PNG symbol, or throw a message meant for the dialog. */
export async function readCustomSymbolFile(file: File): Promise<ImportedSymbolImage> {
  if (file.size > MAX_CUSTOM_SYMBOL_FILE_BYTES) fail('The file is larger than 1 MiB.');
  const name = file.name.toLowerCase();
  const isSvg = file.type === 'image/svg+xml' || name.endsWith('.svg');
  if (isSvg) return fromSvg(await file.text());
  if (file.type === 'image/png' || name.endsWith('.png')) return fromPng(file);
  return fail('Choose a PNG or SVG file.');
}

/** Build the definition stored in the dashboard document (one PNG per definition). */
export function customSymbolDef(name: string, image: ImportedSymbolImage): CustomSymbolDef {
  return {
    id: `cs_${Math.random().toString(36).slice(2, 10)}`,
    name: name.trim().slice(0, 120) || 'Custom symbol',
    width: image.width,
    height: image.height,
    image_data: image.image_data,
  };
}

export function baseName(fileName: string): string {
  return fileName.replace(/\.[^.]+$/, '').slice(0, 120);
}
