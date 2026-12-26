import {test} from 'node:test';
import assert from 'node:assert/strict';
import {allMatches} from '../src/features/dataSources/selection';

test('select all merges distinct IDs across pages and keeps existing selections',async()=>{
  const row=(point_id:string)=>({point_id});
  const seen:(string|null)[]=[];
  const result=await allMatches([row('old')],4,async cursor=>{
    seen.push(cursor);
    return cursor?{items:[row('b'),row('c')],next_cursor:null}:{items:[row('a'),row('b')],next_cursor:'page2'};
  },new AbortController().signal);
  assert.deepEqual(seen,[null,'page2']);
  assert.deepEqual(result.map(r=>r.point_id),['old','a','b','c']);
});
test('overflow, loops and cancellation leave the previous selection intact',async()=>{
  const previous=[{point_id:'keep'}];
  const next=async()=>({items:[{point_id:'new'}],next_cursor:'repeated'});
  await assert.rejects(()=>allMatches(previous,1,next,new AbortController().signal),/exceeds/);
  await assert.rejects(()=>allMatches(previous,4,next,new AbortController().signal),/changed/);
  const ctrl=new AbortController();
  await assert.rejects(()=>allMatches(previous,4,async()=>{ctrl.abort();return next();},ctrl.signal),{name:'AbortError'});
  assert.deepEqual(previous,[{point_id:'keep'}]);
});
