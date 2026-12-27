export type Vertex = [number, number];
export type RegionKind = 'rectangle' | 'polygon';
export interface Region {
  id: string;
  label: string;
  color: string | null;
  vertices: Vertex[];
}

const equal = (a: Vertex, b: Vertex) => a[0] === b[0] && a[1] === b[1];
const between = (p: Vertex, a: Vertex, b: Vertex) =>
  p[0] >= Math.min(a[0], b[0]) && p[0] <= Math.max(a[0], b[0])
  && p[1] >= Math.min(a[1], b[1]) && p[1] <= Math.max(a[1], b[1]);

function side(a: Vertex, b: Vertex, p: Vertex) {
  const u = (b[0] - a[0]) * (p[1] - a[1]);
  const v = (p[0] - a[0]) * (b[1] - a[1]);
  return Math.abs(u - v) <= Number.EPSILON * 8 * (Math.abs(u) + Math.abs(v)) ? 0 : Math.sign(u - v);
}

function intersects(a: Vertex, b: Vertex, c: Vertex, d: Vertex) {
  const s = side(a, b, c), t = side(a, b, d), u = side(c, d, a), v = side(c, d, b);
  return (s * t < 0 && u * v < 0) || (!s && between(c, a, b)) || (!t && between(d, a, b))
    || (!u && between(a, c, d)) || (!v && between(b, c, d));
}

export function bounds(vertices: Vertex[]) {
  const xs = vertices.map(p => p[0]), ys = vertices.map(p => p[1]);
  return [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)] as const;
}

export function rectangle(xMin: number, xMax: number, yMin: number, yMax: number): Vertex[] {
  return [[xMin, yMin], [xMax, yMin], [xMax, yMax], [xMin, yMax]];
}

/** Accept the closing vertex when present, but draw it only once. */
export function validateVertices(input: unknown, kind: RegionKind): { error: string; vertices: Vertex[] } {
  const reject = (error: string) => ({ error, vertices: [] });
  if (!Array.isArray(input) || input.length < 3 || input.length > 100) return reject('Use 3 to 100 vertices.');
  if (!input.every(p => Array.isArray(p) && p.length === 2
      && p.every(x => Number.isFinite(x) && Math.abs(x) <= 1e150))) return reject('Enter finite X and Y coordinates.');
  const vertices = input.slice() as Vertex[];
  if (equal(vertices[0], vertices[vertices.length - 1])) vertices.pop();
  const n = vertices.length;
  if (n < 3 || new Set(vertices.map(p => p.join(','))).size !== n) return reject('Use distinct vertices.');
  if (kind === 'rectangle' && (n !== 4 || vertices.some(([x, y], i) => {
    const next = vertices[(i + 1) % n];
    return x !== next[0] && y !== next[1];
  }))) return reject('A rectangle needs four axis-aligned corners. Choose Polygon for other shapes.');
  for (let i = 0; i < n; i++) {
    const a = vertices[i], b = vertices[(i + 1) % n], c = vertices[(i + 2) % n];
    if (!side(a, b, c) && !between(b, a, c)) return reject('Edges must not double back.');
    for (let j = i + 2; j < n; j++) {
      if (!i && j === n - 1) continue;
      if (intersects(a, b, vertices[j], vertices[(j + 1) % n])) return reject('Edges must not cross or touch.');
    }
  }
  return { vertices, error: '' };
}

/** Odd-even crossings in process units. Test edges first so both boundary
 * policies work on horizontal edges, corners and concave polygons. */
export function contains(vertices: Vertex[], p: Vertex, inclusive: boolean): boolean {
  let inside = false;
  for (let i = 0, j = vertices.length - 1; i < vertices.length; j = i++) {
    const a = vertices[j], b = vertices[i];
    const s = side(a, b, p);
    if (!s && between(p, a, b)) return inclusive;
    if ((a[1] > p[1]) !== (b[1] > p[1]) && (s > 0) === (b[1] > a[1])) inside = !inside;
  }
  return inside;
}

export function parseVertices(lines: string) {
  const vertices: Vertex[] = [];
  for (const [i, line] of lines.split(/\r?\n/).entries()) {
    if (!line.trim()) continue;
    const parts = line.trim().split(/\s*,\s*|\s+/);
    if (parts.length !== 2 || parts.some(p => !p || !Number.isFinite(Number(p)))) {
      return { error: 'Line ' + (i + 1) + ' needs an X, Y pair.', vertices: [] as Vertex[] };
    }
    vertices.push([Number(parts[0]), Number(parts[1])]);
  }
  return validateVertices(vertices, 'polygon');
}
