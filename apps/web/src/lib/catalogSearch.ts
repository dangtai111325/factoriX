/** Match a full installation label as one phrase. Otherwise "01" in SL-401 could select Edge 02. */
export function catalogSearch(query: string, sources: readonly { originLabel?: string }[]) {
  const normalize = (text: string) => text.trim().toLowerCase().replace(/\s+/g, ' ');
  const phrase = ' ' + normalize(query) + ' ';
  if (phrase.trim() === '') return () => true;
  let origin = '';
  for (const source of sources) {
    const label = normalize(source.originLabel || '');
    if (label.length > origin.length && phrase.includes(' ' + label + ' ')) origin = label;
  }
  const terms = (origin ? phrase.replace(' ' + origin + ' ', ' ') : phrase).split(' ').filter(Boolean);
  return (label: string | undefined, text: string) => {
    if (origin && normalize(label || '') !== origin) return false;
    const haystack = ((label || '') + ' ' + text).toLowerCase();
    return terms.every(term => haystack.includes(term));
  };
}
