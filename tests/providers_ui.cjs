const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'../review.html'),'utf8');new Function(html.match(/<script>([\s\S]*?)<\/script>/)[1]);
const node=()=>({innerHTML:'',textContent:'',value:''});
const panel=node(),status=node(),results=node(),preview=node(),choice=node(),profile={value:'anime'},query={value:'Naruto'},provider={value:'auto'},search=node(),remember=node(),apply=node(),use=node(),forget=node();
const picked={dataset:{providerResult:'0'}};results.querySelectorAll=()=>[picked];
const elements={'.provider-panel':panel,'.provider-status':status,'.provider-results':results,'.provider-preview':preview,'.provider-choice':choice,
 '.provider-profile':profile,'.provider-query':query,'.provider-select':provider,'.provider-search':search,'.provider-remember':remember,'.provider-apply':apply,'.provider-use':use,'.provider-forget':forget};
const ctx={URLSearchParams,Event,$:s=>elements[s],destOf:(p,it)=>it.name};vm.createContext(ctx);
vm.runInContext(html.slice(html.indexOf('const esc ='),html.indexOf('const safe =')),ctx);
vm.runInContext(html.slice(html.indexOf('function providerPanel('),html.indexOf('function card(')),ctx);
const p={folder:'DISC',kind:'tv',title:'Naruto',season:1,items:[{source:'a.mkv',name:'Old manual name'}]};
assert(ctx.providerPanel(p).includes('Use priority'));
assert(ctx.providerPanel({...p,title:'<show>'}).includes('&lt;show&gt;'));
(async()=>{
 let saved=null,preference=null,applied=null;
 const rebuilt={...p,title:'New title',tmdb_id:'42',items:[{source:'a.mkv',name:'New s01e01',action:'move'}]};
 ctx.api=async(url,body)=>{
  if(url==='/api/hold')return {};
  if(url.startsWith('/api/providers/preferences'))return {family:{key:'naruto',label:'Naruto'},preference,preferences:preference?[preference]:[]};
  if(url.startsWith('/api/providers/search'))return {attempts:[{provider:'anidb',message:'Disabled.'},{provider:'tmdb',message:'1 results.'}],results:[{provider:'tmdb',id:'42',title:'<Show>',year:'2001'}]};
  if(url==='/api/rematch'){assert.equal(body.preview,true);assert.equal(body.plan.items[0].name,'Old manual name');return {plan:rebuilt};}
  if(url==='/api/save'){saved=body.plan;return {ok:true};}
  if(url==='/api/providers/remember'){assert.equal(body.profile,'anime');preference={key:'naruto',label:'Naruto',provider:'tmdb',id:'42',title:'New title',order:'default',profile:'anime'};return {preference};}
  if(url==='/api/providers/forget'){preference=null;return {ok:true};}
  throw new Error(url);
 };
 ctx.wireProviders({dispatchEvent(){}},p,plan=>applied=plan);
 panel.open=true;await panel.ontoggle();assert(p.hold);assert(choice.innerHTML.includes('Naruto'));
 await search.onclick();assert(status.textContent.includes('anidb: Disabled'));assert(results.innerHTML.includes('&lt;Show&gt;'));
 await picked.onclick();assert(preview.innerHTML.includes('New s01e01'));assert.equal(saved,null);assert.equal(p.items[0].name,'Old manual name');
 p.title='Edited';await apply.onclick();assert.equal(saved,null);assert(status.textContent.includes('review changed'));
 p.title='Naruto';await picked.onclick();await apply.onclick();assert.equal(saved.title,'New title');assert.equal(applied,rebuilt);
 await remember.onclick();assert.equal(preference.profile,'anime');assert(choice.innerHTML.includes('Load saved choice'));
 await forget.onclick();assert.equal(preference,null);
 console.log('Provider priority UI, TMDB preview/apply, stale edits, remember and forget passed.');
})().catch(e=>{console.error(e);process.exitCode=1;});
