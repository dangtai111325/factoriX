import assert from 'node:assert/strict';
import {test} from 'node:test';
import {randomUUID} from 'node:crypto';
import {makeSignalExportBatch,setSignalExportBatch,type ExportConsent} from '../src/features/integrations/applicationsApi';
const center=randomUUID();
const signal=(overrides:Partial<ExportConsent>={}):ExportConsent=>({
  signal_id:randomUUID(),label:'Temperature',path:'Kiln / Temperature',enabled:false,peer_installation_id:center,
  origin_epoch:4,policy_revision:7,...overrides,
});
test('bounded consent preserves an exact set, peer identity, epoch, revision and chosen action',()=>{
  const a=signal(), b=signal();
  assert.deepEqual(makeSignalExportBatch([a,b,a],true),{signal_ids:[a.signal_id,b.signal_id],enabled:true,
    peer_installation_id:center,origin_epoch:4,policy_revision:7});
  assert.throws(()=>makeSignalExportBatch([],true));
  assert.throws(()=>makeSignalExportBatch(Array.from({length:101},()=>signal()),true));
  assert.equal(makeSignalExportBatch(Array.from({length:100},()=>signal()),true).signal_ids.length,100);
  for(const mismatch of [{enabled:true},{origin_epoch:5},{policy_revision:8},{peer_installation_id:randomUUID()}]){
    assert.throws(()=>makeSignalExportBatch([a,{...b,...mismatch}],true));
  }
});
test('withdraw sends one POST and requires confirmation of exactly the requested set',async t=>{
  Object.defineProperty(globalThis,'document',{value:{cookie:''},configurable:true});
  t.after(()=>Reflect.deleteProperty(globalThis,'document'));
  const rows=[signal({enabled:true}),signal({enabled:true})], expected=makeSignalExportBatch(rows,false);
  let received=0,valid=true;
  t.mock.method(globalThis,'fetch',async(path:RequestInfo,init:RequestInit)=>{
    received++;
    assert.equal(path,'/api/v1/integrations/external-exports/signals/batch');
    assert.equal(init.method,'POST');
    assert.deepEqual(JSON.parse(String(init.body)),expected);
    return Response.json({...expected,signal_ids:valid?[...expected.signal_ids].reverse():[rows[0].signal_id,rows[0].signal_id],
      catalog_revision:85,center_confirmed:false});
  });
  assert.equal((await setSignalExportBatch(rows,false)).center_confirmed,false);
  assert.equal(received,1);
  valid=false;
  await assert.rejects(()=>setSignalExportBatch(rows,false),/confirm the exact batch/);
});
