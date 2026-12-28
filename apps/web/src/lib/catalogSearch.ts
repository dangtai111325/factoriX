/** Match a full installation label as one phrase. A substring of an asset code must not select another source. */
export function catalogSearch(query: string, sources: readonly { originLabel?: string }[]) {
  const normalize = (text: string) => text.normalize('NFD').replace(/[\u0300-\u036f]/g,'').replace(/[đĐ]/g,'d').trim().toLowerCase().replace(/\s+/g, ' ');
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
    const haystack = normalize((label || '') + ' ' + text);
    return terms.every(term => haystack.includes(term));
  };
}
