import {initializeTestEnvironment,assertFails,assertSucceeds} from '@firebase/rules-unit-testing';
import {doc,getDoc,setDoc,deleteDoc,writeBatch,serverTimestamp,Timestamp,collection,getDocs,query,limit} from 'firebase/firestore';
import {readFileSync} from 'node:fs';
const env=await initializeTestEnvironment({projectId:'demo-vinnas',firestore:{rules:readFileSync('firestore.rules','utf8')}});
try{
await env.withSecurityRulesDisabled(async c=>{
 const db=c.firestore();
 for(const [uid,unit,role,status] of [['a','102','resident','approved'],['b','103','resident','approved'],['adm','101','administrative','approved'],['rev','104','resident','revoked']]){
 await setDoc(doc(db,'users',uid),{email:uid+'@example.test',name:uid,unit,role,status});
 await setDoc(doc(db,'residents',unit),{owner:uid});
 await setDoc(doc(db,'finance_units',unit,'months','2026-11'),{paymentSchema:1,authorizedUid:uid});
 await setDoc(doc(db,'resident_projection_scopes',unit),{enabled:true,authorizedUid:uid});
 await setDoc(doc(db,'unit_notices',unit,'messages','n1'),{subject:'Teste'});
 }
 await setDoc(doc(db,'finance_admin','2026-11'),{statementSchema:2});
 for(const col of ['cora_import_private','cora_invoice_private','registration_claims','registration_decisions','registration_review_private','unit_payer_links','resident_contact_preferences','unit_access_preferences','portal_audit']) await setDoc(doc(db,col,col==='unit_payer_links'||col==='resident_contact_preferences'||col==='unit_access_preferences'?'103':'x'),{private:true});
 await setDoc(doc(db,'finance_public','2026-11'),{ok:true});
});
const ctx=(uid,verified=true)=>env.authenticatedContext(uid,{email:uid+'@example.test',email_verified:verified}).firestore();
const masterCtx=env.authenticatedContext('masteruid',{email:'washington.s.souza@gmail.com',email_verified:true,firebase:{sign_in_provider:'google.com'}}).firestore();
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
['partial finance scope without fields denies',async()=>{
 await setScope({});
 await assertFails(getDoc(doc(a,'finance_units','102','months','2026-11')));
}],
['partial finance scope without UID denies',async()=>{
 await setScope({enabled:true});
 await assertFails(getDoc(doc(a,'finance_units','102','months','2026-11')));
}],
['partial finance scope without enabled denies',async()=>{
 await setScope({authorizedUid:'a'});
 await assertFails(getDoc(doc(a,'finance_units','102','months','2026-11')));
}],
['missing scope denies resident finance (fail-closed), Master/admin unaffected',async()=>{
 await env.withSecurityRulesDisabled(c=>deleteDoc(doc(c.firestore(),'resident_projection_scopes','102')));
 await assertFails(getDoc(doc(a,'finance_units','102','months','2026-11')));
 await assertFails(getDoc(doc(ctx('b'),'finance_units','102','months','2026-11')));
 await assertSucceeds(getDoc(doc(masterCtx,'finance_units','102','months','2026-11')));
 await assertSucceeds(getDoc(doc(adm,'finance_units','102','months','2026-11')));
 await setScope({enabled:true,authorizedUid:'a'});
 await assertSucceeds(getDoc(doc(a,'finance_units','102','months','2026-11')));
}],
['scope readable only by Master and never client-writable',async()=>{
 await setScope({enabled:true,authorizedUid:'a'});
 await assertSucceeds(getDoc(doc(masterCtx,'resident_projection_scopes','102')));
 await assertFails(getDoc(doc(a,'resident_projection_scopes','102')));
 await assertFails(getDoc(doc(adm,'resident_projection_scopes','102')));
 await assertFails(setDoc(doc(adm,'resident_projection_scopes','102'),{enabled:true,authorizedUid:'adm'}));
 await assertFails(setDoc(doc(masterCtx,'resident_projection_scopes','102'),{enabled:true,authorizedUid:'masteruid'}));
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
['balance refresh only accepts the current singleton',async()=>{
 await assertFails(setDoc(doc(adm,'balance_refresh_requests','spam'),{status:'pending',requestedAt:serverTimestamp(),requestedBy:'adm'}));
 await assertSucceeds(setDoc(doc(masterCtx,'balance_refresh_requests','spam2'),{status:'pending',requestedBy:'masteruid',requestedAt:serverTimestamp()}));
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
['audit read denied',()=>assertFails(getDoc(doc(a,'portal_audit','test')))],
['IDOR residents list denied',()=>assertFails(getDocs(collection(a,'residents')))],
['IDOR other user denied',()=>assertFails(getDoc(doc(a,'users','b')))],
['IDOR users list denied',()=>assertFails(getDocs(collection(a,'users')))],
['IDOR cora import denied',()=>assertFails(getDoc(doc(a,'cora_import_private','x')))],
['IDOR cora invoice denied',()=>assertFails(getDoc(doc(a,'cora_invoice_private','x')))],
['IDOR payer link other denied',()=>assertFails(getDoc(doc(a,'unit_payer_links','103')))],
['IDOR contact prefs other denied',()=>assertFails(getDoc(doc(a,'resident_contact_preferences','103')))],
['IDOR registration claim other denied',()=>assertFails(getDoc(doc(a,'registration_claims','x')))],
['IDOR registration decision denied',()=>assertFails(getDoc(doc(a,'registration_decisions','x')))],
['IDOR notices list other denied',()=>assertFails(getDocs(collection(a,'unit_notices','103','messages')))],
['anonymous finance_public denied',()=>assertFails(getDoc(doc(anon,'finance_public','2026-11')))],
['unknown collection denied',()=>assertFails(getDoc(doc(a,'qualquer_colecao','x')))],
['Master total: create edit with full CPF and delete any registry',async()=>{
 const reg=doc(masterCtx,'residents','602');
 await assertSucceeds(setDoc(reg,{owner:'Teste',responsible:'Teste',cpf:'00000000000',phone:'',email:'teste@example.test',occupation:'Desocupado',count:0,start:'',updatedBy:'masteruid',updatedAt:serverTimestamp()}));
 await assertSucceeds(setDoc(reg,{owner:'Teste 2',responsible:'Teste',cpf:'00000000000',phone:'85999999999',email:'teste@example.test',occupation:'Desocupado',count:0,start:'',updatedBy:'masteruid',updatedAt:serverTimestamp()}));
 await assertFails(deleteDoc(doc(adm,'residents','602')));
 await assertSucceeds(deleteDoc(reg));
 await assertSucceeds(getDoc(doc(masterCtx,'finance_units','103','months','2026-11')));
}],
['upload fake pdf rules denied',async()=>{const batch=writeBatch(adm);batch.set(doc(adm,'accountability_publications','fake'),{title:'x',month:'2026-11',type:'pdf',publishedBy:'adm',publishedAt:serverTimestamp()});batch.set(doc(adm,'accountability_contents','fake'),{pdf:'bm90IHBkZg=='});await assertFails(batch.commit());}],
['upload oversized pdf rules denied',async()=>{const batch=writeBatch(adm);batch.set(doc(adm,'accountability_publications','big'),{title:'x',month:'2026-11',type:'pdf',publishedBy:'adm',publishedAt:serverTimestamp()});batch.set(doc(adm,'accountability_contents','big'),{pdf:'JVBERi0'+'A'.repeat(900001)});await assertFails(batch.commit());}],
['terms acceptance own create read reconsider and immutable history',async()=>{
 const decision=(uid,decisionValue,overrides={})=>({uid,email:uid+'@example.test',termsVersion:'1.0-2026-12-31',privacyVersion:'1.0-2026-12-31',decision:decisionValue,decidedAt:serverTimestamp(),...overrides});
 const writeDecision=(db,uid,decisionValue,eventId,overrides={})=>{
  const batch=writeBatch(db);
  batch.set(doc(db,'terms_acceptances',uid),decision(uid,decisionValue,overrides));
  batch.set(doc(db,'terms_acceptance_events',eventId),decision(uid,decisionValue,overrides));
  return batch.commit();
 };
 await assertSucceeds(writeDecision(a,'a','declined','a-declined'));
 await assertSucceeds(getDoc(doc(a,'terms_acceptances','a')));
 await assertFails(getDoc(doc(ctx('b'),'terms_acceptances','a')));
 await assertFails(getDocs(collection(a,'terms_acceptances')));
 await assertFails(getDoc(doc(a,'terms_acceptance_events','a-declined')));
 await assertSucceeds(writeDecision(a,'a','accepted','a-accepted'));
 await assertFails(setDoc(doc(a,'terms_acceptance_events','a-declined'),decision('a','accepted')));
 await assertFails(writeDecision(a,'a','accepted','a-forged-email',{email:'b@example.test'}));
 await assertFails(writeDecision(a,'b','accepted','a-forged-uid'));
 await assertFails(writeDecision(a,'a','maybe','a-invalid-decision'));
 await assertFails(writeDecision(a,'a','accepted','a-invalid-version',{termsVersion:'latest'}));
 await assertFails(writeDecision(a,'a','accepted','a-extra-field',{unit:'102'}));
 await assertFails(writeDecision(ctx('a',false),'a','accepted','a-unverified'));
 await assertFails(writeDecision(anon,'a','accepted','anon'));
 await assertFails(writeDecision(a,'a','declined','a-flip-decline'));
 await assertFails(setDoc(doc(a,'terms_acceptance_events','a-orphan'),decision('a','accepted')));
 await assertSucceeds(getDoc(doc(masterCtx,'terms_acceptances','a')));
 await assertSucceeds(getDocs(collection(masterCtx,'terms_acceptances')));
 await assertSucceeds(getDoc(doc(masterCtx,'terms_acceptance_events','a-accepted')));
}]];

for(const [name,run] of tests){await run();console.log('PASS',name);}
}finally{await env.cleanup();}
