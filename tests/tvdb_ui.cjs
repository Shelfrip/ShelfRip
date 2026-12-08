const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'../review.html'),'utf8');new Function(html.match(/<script>([\s\S]*?)<\/script>/)[1]);
const node=()=>({innerHTML:'',textContent:'',value:''});
const panel=node(),status=node(),results=node(),orders=node(),mapping=node(),preview=node();
const query={value:'Example'},search=node(),select={dataset:{tvdb:'42'}},order={value:'dvd'},season={value:'2'},load=node(),build=node(),apply=node();
const codes=[{dataset:{j:'0'},value:'S02E01'},{dataset:{j:'1'},value:'extra'}];
results.querySelectorAll=()=>[select];mapping.querySelectorAll=()=>codes;
const elements={'.tvdb-panel':panel,'.tvdb-status':status,'.tvdb-results':results,'.tvdb-orders':orders,'.tvdb-mapping':mapping,'.tvdb-preview':preview,
 '.tvdb-query':query,'.tvdb-search':search,'.tvdb-order':order,'.tvdb-season':season,'.tvdb-load':load,'.tvdb-build':build,'.tvdb-apply':apply};
const p={folder:'DISC',title:'Example',items:[{source:'a.mkv',name:'Old name',role:'episode',action:'move'},{source:'b.mkv',name:'Extra',role:'extra',action:'move'}]};
const series={id:'42',title:'<Show>',order:'dvd',order_name:'DVD Order',season:2,episodes:[{code:'S02E01',title:'<First>'}]};
const proposed={items:[{source:'a.mkv',name:'New s02e01',action:'move',dest_dir:'TV/Season 2'}]};
const ctx={ENABLED_PROVIDERS:{tvdb:true},Event,URLSearchParams,$:s=>elements[s],destOf:(p,it)=>it.dest_dir+'/'+it.name};
vm.createContext(ctx);vm.runInContext(html.slice(html.indexOf('const esc ='),html.indexOf('const safe =')),ctx);
vm.runInContext(html.slice(html.indexOf('function tvdbPanel('),html.indexOf('function card(')),ctx);
assert(ctx.tvdbPanel(p).includes('https://thetvdb.com/'));
ctx.ENABLED_PROVIDERS={};assert.equal(ctx.tvdbPanel(p),'');
ctx.ENABLED_PROVIDERS={tvdb:false};assert.equal(ctx.tvdbPanel(p),'');
ctx.ENABLED_PROVIDERS={tvdb:true};assert(ctx.tvdbPanel(p).includes('https://thetvdb.com/'));
assert(ctx.tvdbMapping(p,series).includes('&lt;First&gt;'));
const prior={...p,metadata_provider:'tvdb',provider_id:'42',episode_order:'official',season:2,items:[{...p.items[0],tvdb_codes:['S02E01']}]};
assert(!ctx.tvdbMapping(prior,series).includes('value="S02E01"'));
ctx.fmtOf=()=> 'dvd';
vm.runInContext(html.slice(html.indexOf('function collection('),html.indexOf('function caseHtml(')),ctx);
const spine={kind:'tv',metadata_provider:'tvdb',provider_id:'42',season:1,episodes:[1],extras:0,xp:1};
const sets=ctx.collection({spines:[{...spine,episode_order:'dvd'},{...spine,episode_order:'official'},{...spine,episode_order:'dvd'}]});
assert.equal(sets.length,2);assert.equal(sets[0].discs.length,2);

(async()=>{
  let applied=null,applyCalls=0,pending=null,delayPreview=false;
  ctx.api=async(url,body)=>{
    if(url==='/api/hold')return {};
    if(url.startsWith('/api/tvdb/search'))return {results:[{id:'42',title:'<Show>',year:'2001'}]};
    if(url.startsWith('/api/tvdb/orders'))return {orders:[{id:'dvd',name:'DVD Order'}]};
    if(url.startsWith('/api/tvdb/series')){assert(url.includes('order=dvd'));assert(url.includes('season=2'));return {series};}
    if(url==='/api/tvdb/preview'){
      assert.equal(body.assignments['a.mkv'],'S02E01');assert.equal(body.order,'dvd');
      if(delayPreview)return await new Promise(resolve=>pending=resolve);
      return {plan:proposed,signature:'fixture-signature'};
    }
    if(url==='/api/tvdb/apply'){applyCalls++;assert.equal(body.signature,'fixture-signature');return {plan:{...proposed,metadata_provider:'tvdb'}};}
    throw new Error(url);
  };
  ctx.wireTvdb({dispatchEvent(){}},p,plan=>applied=plan);
  panel.open=true;await panel.ontoggle();assert(p.hold);
  await search.onclick();assert(results.innerHTML.includes('&lt;Show&gt;'));
  await select.onclick();assert(orders.innerHTML.includes('Episode order'));
  await load.onclick();assert(mapping.innerHTML.includes('DVD Order'));
  await build.onclick();assert(preview.innerHTML.includes('TV/Season 2/New s02e01'));
  p.title='Changed';await apply.onclick();assert.equal(applyCalls,0);assert(status.textContent.includes('review changed'));
  p.title='Example';await build.onclick();await apply.onclick();assert.equal(applied.metadata_provider,'tvdb');
  orders.oninput();assert.equal(preview.innerHTML,'');assert.equal(mapping.innerHTML,'');
  await load.onclick();delayPreview=true;const promise=build.onclick();
  mapping.oninput();pending({plan:proposed,signature:'stale'});await promise;
  assert.equal(preview.innerHTML,'');
  console.log('TheTVDB search, order selection, mapping, preview/apply and stale-preview guards passed.');
})().catch(e=>{console.error(e);process.exitCode=1;});
