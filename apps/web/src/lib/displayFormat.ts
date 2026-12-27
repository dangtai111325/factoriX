/** Presentation only. Keep timestamps and numeric values in data contracts and files unchanged. */
type Profile = { locale?: string | null; timezone?: string | null };
type Instant = number | string | Date;

const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
const browserLocale = Intl.NumberFormat().resolvedOptions().locale || 'en-US';
let locale = browserLocale;
let zone = browserZone;
let clock = makeClock(zone);
const numberFormats = new Map<string, Intl.NumberFormat>();

function makeClock(timeZone: string) {
  return new Intl.DateTimeFormat('en-GB', {
    calendar: 'gregory', numberingSystem: 'latn', timeZone, hourCycle: 'h23',
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit',
  });
}

/** Configure once per authenticated browser session, before mounting its pages. */
export function configureDisplay(profile?: Profile | null) {
  const requested = profile?.locale?.trim().replace(/_/g, '-') || browserLocale;
  try {
    locale = Intl.NumberFormat.supportedLocalesOf(requested)[0] || browserLocale;
  } catch {
    locale = browserLocale;
  }
  numberFormats.clear();
  try {
    clock = makeClock(profile?.timezone?.trim() || browserZone);
  } catch {
    clock = makeClock(browserZone);
  }
  zone = clock.resolvedOptions().timeZone;
}

export function displayLocale() { return locale; }
export function displayTimeZone() { return zone; }

export function displayNumber(value: number, options: Intl.NumberFormatOptions = {}): string {
  if (!Number.isFinite(value)) return '—';
  const key = JSON.stringify(options);
  let format = numberFormats.get(key);
  if (!format) {
    format = new Intl.NumberFormat(locale, options);
    if (numberFormats.size >= 64) numberFormats.clear();
    numberFormats.set(key, format);
  }
  return format.format(value);
}

export function displayParts(value: Instant) {
  const date = value instanceof Date ? value : new Date(value);
  if (!Number.isFinite(date.getTime())) return null;
  const parts = { year: 0, month: 0, day: 0, hour: 0, minute: 0, second: 0, millisecond: date.getUTCMilliseconds() };
  for (const item of clock.formatToParts(date)) {
    if (item.type === 'year' || item.type === 'month' || item.type === 'day' ||
        item.type === 'hour' || item.type === 'minute' || item.type === 'second') {
      parts[item.type] = Number(item.value);
    }
  }
  return parts;
}

const pad = (n: number, width = 2) => String(n).padStart(width, '0');
export function displayTimestamp(value: Instant, withMs = true) {
  const d = displayParts(value);
  if (!d) return '—';
  return pad(d.year, 4) + '-' + pad(d.month) + '-' + pad(d.day) + ' ' +
    pad(d.hour) + ':' + pad(d.minute) + ':' + pad(d.second) + (withMs ? '.' + pad(d.millisecond, 3) : '');
}

export function offsetMs(at: number) {
  const d = displayParts(at);
  if (!d) return NaN;
  return Date.UTC(d.year, d.month - 1, d.day, d.hour, d.minute, d.second, d.millisecond) - at;
}

/** Reject nonexistent or ambiguous wall times. Never move an operator's selection by an hour silently. */
export function fromDisplayInput(value: string): number | null {
  if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d{1,3})?)?$/.test(value)) return null;
  const wall = Date.parse(value + 'Z');
  if (!Number.isFinite(wall) || !new Date(wall).toISOString().startsWith(value)) return null;
  const day = 86400000;
  const offsets = new Set([offsetMs(wall - day), offsetMs(wall), offsetMs(wall + day)]);
  const times = [...offsets].map(delta => wall - delta).filter(t => t + offsetMs(t) === wall);
  return times.length === 1 ? times[0] : null;
}

export function offsetLabel(at: number) {
  const minutes = Math.round(offsetMs(at) / 60000);
  return 'UTC' + (minutes >= 0 ? '+' : '-') + pad(Math.floor(Math.abs(minutes) / 60)) + ':' + pad(Math.abs(minutes) % 60);
}
