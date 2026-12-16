import {initializeTestEnvironment,assertFails,assertSucceeds} from '@firebase/rules-unit-testing';
import {doc,getDoc,setDoc,writeBatch,serverTimestamp,Timestamp,collection,getDocs,query,limit} from 'firebase/firestore';
import {readFileSync} from 'node:fs';
const env=await initializeTestEnvironment({projectId:'demo-vinnas',firestore:{rules:readFileSync('firestore.rules','utf8')}});
try{
await env.withSecurityRulesDisabled(async c=>{
 const db=c.firestore();
 for(const [uid,unit,role,status] of [['a','102','resident','approved'],['b','103','resident','approved'],['adm','101','administrative','approved'],['rev','104','resident','revoked']]){
 await setDoc(doc(db,'users',uid),{email:uid+'@example.test',name:uid,unit,role,status});
 await setDoc(doc(db,'residents',unit),{owner:uid});
 await setDoc(doc(db,'finance_units',unit,'months','2026-11'),{paymentSchema:1,authorizedUid:uid});
 await setDoc(doc(db,'unit_notices',unit,'messages','n1'),{subject:'Teste'});
 }
 await setDoc(doc(db,'finance_admin','2026-11'),{statementSchema:2});
});
const ctx=(uid,verified=true)=>env.authenticatedContext(uid,{email:uid+'@example.test',email_verified:verified}).firestore();
const a=ctx('a'),adm=ctx('adm'),rev=ctx('rev'),anon=env.unauthenticatedContext().firestore();
async function setScope(data) {
 return env.withSecurityRulesDisabled(c =>
  setDoc(doc(c.firestore(),'resident_projection_scopes','102'),data));
}
const tests=[
['own resident',()=>assertSucceeds(getDoc(doc(a,'residents','102')))],
['other resident',()=>assertFails(getDoc(doc(a,'residents','103')))],
['own finance',()=>assertSucceeds(getDoc(doc(a,'finance_units','102','months','2026-11')))],
['disabled finance scope denies an existing projection',async()=>{
 await setScope({enabled:false,authorizedUid:'a'});
 await assertFails(getDoc(doc(a,'finance_units','102','months','2026-11')));
}],
['reassigned finance scope denies a previous UID',async()=>{
 await setScope({enabled:true,authorizedUid:'b'});
 await assertFails(getDoc(doc(a,'finance_units','102','months','2026-11')));
}],
['re-enabled finance scope allows the current UID',async()=>{
 await setScope({enabled:true,authorizedUid:'a'});
 await assertSucceeds(getDoc(doc(a,'finance_units','102','months','2026-11')));
}],
['other finance',()=>assertFails(getDoc(doc(a,'finance_units','103','months','2026-11')))],
['admin finance denied resident',()=>assertFails(getDoc(doc(a,'finance_admin','2026-11')))],
['admin finance allowed',()=>assertSucceeds(getDoc(doc(adm,'finance_admin','2026-11')))],
['financial history pages allowed to admin',()=>assertSucceeds(getDocs(query(collection(adm,'finance_admin'),limit(100))))],
['financial history denied to resident',()=>assertFails(getDocs(query(collection(a,'finance_admin'),limit(100))))],
['financial history requires bounded pages',()=>assertFails(getDocs(collection(adm,'finance_admin')))],
['financial write denied admin',()=>assertFails(setDoc(doc(adm,'finance_admin','2026-11'),{statementSchema:2}))],
['admin can request balance refresh repeatedly after worker marks it done',async()=>{
 const request=doc(adm,'balance_refresh_requests','current');
 await assertSucceeds(setDoc(request,{status:'pending',requestedAt:serverTimestamp(),requestedBy:'adm'}));
 await env.withSecurityRulesDisabled(c=>setDoc(doc(c.firestore(),'balance_refresh_requests','current'),{
  status:'done',requestedAt:Timestamp.now(),requestedBy:'adm',processedAt:serverTimestamp()
 }));
 await assertSucceeds(setDoc(request,{status:'pending',requestedAt:serverTimestamp(),requestedBy:'adm'},{merge:true}));
 await assertFails(setDoc(request,{status:'pending',requestedAt:serverTimestamp(),requestedBy:'a'},{merge:true}));
}],
['resident cannot request balance refresh',()=>assertFails(setDoc(doc(a,'balance_refresh_requests','current'),{
 status:'pending',requestedAt:serverTimestamp(),requestedBy:'a'
}))],
['revoked denied',()=>assertFails(getDoc(doc(rev,'residents','104')))],
['anonymous denied',()=>assertFails(getDoc(doc(anon,'residents','102')))],
['unverified denied',()=>assertFails(getDoc(doc(ctx('a',false),'residents','102')))],
['own notice',()=>assertSucceeds(getDoc(doc(a,'unit_notices','102','messages','n1')))],
['other notice',()=>assertFails(getDoc(doc(a,'unit_notices','103','messages','n1')))],
['forged receipt',()=>assertFails(setDoc(doc(a,'unit_notices','102','messages','n1','receipts','b'),{uid:'b',name:'b',confirmedAt:serverTimestamp()}))],
['own receipt',()=>assertSucceeds(setDoc(doc(a,'unit_notices','102','messages','n1','receipts','a'),{uid:'a',name:'a',confirmedAt:serverTimestamp()}))],
['weekly statement quota',async()=>{
 const quota=doc(a,'resident_statement_quota','a');
 await assertFails(getDoc(doc(adm,'resident_statement_quota','a')));
 await assertFails(setDoc(doc(a,'resident_statement_quota','b'),{latest:serverTimestamp(),previous:null}));
 await assertSucceeds(setDoc(quota,{latest:serverTimestamp(),previous:null}));
 const first=(await getDoc(quota)).data().latest;
 await assertFails(setDoc(quota,{latest:serverTimestamp(),previous:null}));
 await assertSucceeds(setDoc(quota,{latest:serverTimestamp(),previous:first}));
 const second=(await getDoc(quota)).data().latest;
 await assertFails(setDoc(quota,{latest:serverTimestamp(),previous:second}));
 await env.withSecurityRulesDisabled(c=>setDoc(doc(c.firestore(),'resident_statement_quota','a'),{
  latest:second,previous:Timestamp.fromMillis(Date.now()-8*24*60*60*1000)
 }));
 await assertSucceeds(setDoc(quota,{latest:serverTimestamp(),previous:second}));
}],
['accountability documents published and read by authorized profiles',async()=>{
 const publish=(db,id,type,data,author)=>{
  const batch=writeBatch(db);
  batch.set(doc(db,'accountability_publications',id),{title:'Simulado',month:'2026-11',type,publishedBy:author,publishedAt:serverTimestamp()});
  batch.set(doc(db,'accountability_contents',id),data);
  return batch.commit();
 };
 await assertSucceeds(publish(adm,'analysis','analysis',{text:'Análise simulada.'},'adm'));
 await assertSucceeds(publish(adm,'pdf','pdf',{pdf:'JVBERi0xLjQK'},'adm'));
 await assertSucceeds(getDoc(doc(a,'accountability_contents','pdf')));
 await assertSucceeds(getDocs(query(collection(a,'accountability_publications'),limit(25))));
 await assertFails(getDocs(collection(a,'accountability_contents')));
 await assertFails(getDoc(doc(anon,'accountability_contents','pdf')));
 await assertFails(publish(a,'resident','analysis',{text:'Simulado'},'a'));
 await assertFails(publish(adm,'invalid','pdf',{text:'Simulado'},'adm'));
}],
['audit read denied',()=>assertFails(getDoc(doc(a,'portal_audit','test')))]];
for(const [name,run] of tests){await run();console.log('PASS',name);}
}finally{await env.cleanup();}
