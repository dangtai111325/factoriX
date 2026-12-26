/** Read every page of the same filtered catalog, or keep the old selection on overflow or failure. */
export async function allMatches<T extends {point_id:string}>(existing:T[],limit:number,
  read:(cursor:string|null)=>Promise<{items:T[];next_cursor:string|null}>,signal:AbortSignal):Promise<T[]> {
  const found = new Map(existing.map(s=>[s.point_id,s]));
  const used = new Set<string>();
  let cursor:string|null=null;
  do {
    signal.throwIfAborted();
    const page=await read(cursor);
    signal.throwIfAborted();
    for(const source of page.items) found.set(source.point_id,source);
    if(found.size>limit) throw new Error('This selection exceeds '+limit+' sources. Narrow the filters or select a page.');
    cursor=page.next_cursor;
    if(cursor && used.has(cursor))throw new Error('The catalog changed while selecting. Reload the results.');
    if(cursor)used.add(cursor);
  }while(cursor);
  return [...found.values()];
}
