// "Share without ripping": the drive card's button and the Review card's "Not sure" boxes.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'../review.html'),'utf8');
const ctx={SHARING:true,SERVER_NAME:'Plex',pctOf:()=>0,progText:()=>'',gb:String,sent:[],esc:String,
  $:(sel,el)=>el.one[sel]};
vm.createContext(ctx);
const cut=(a,b)=>html.slice(html.indexOf(a),html.indexOf(b,html.indexOf(a)));
vm.runInContext(cut('const isScan =','function homePanels(').replace(/const (isScan|canShare|stateText) =/g,'var $1 ='),ctx);
vm.runInContext(cut('function scanBar(','function card('),ctx);

const d=x=>({loaded:true,label:'A',rip_label:'A',...x});
assert(ctx.canShare(d({})));assert(ctx.canShare(d({state:'in_plex',already:true})),'a disc you already have');
for (const no of [{loaded:false},{audio:true},{ripping:true},{elsewhere:true},{filing:{}},{state:'scanned'}]) assert(!ctx.canShare(d(no)),JSON.stringify(no));
ctx.SHARING=false;assert(!ctx.canShare(d({})),'sharing is off');ctx.SHARING=true;
assert.match(ctx.stateText(d({ripping:true,state:'reading'})),/Nothing is ripped/);
assert.equal(ctx.stateText(d({state:'shared',message:'Shared 3 titles',already:true})),'Shared 3 titles');
assert.match(ctx.stateText(d({state:'shared',rip_label:'B',already:true})),/^Ripped/,'another disc is in now');

(async()=>{
  const p={folder:'F',items:[{unsure:true},{}]};
  assert.match(ctx.scanBar(p),/1 title is marked/);assert.match(ctx.scanLine(p.items[0],0),/checked/);
  const box={dataset:{j:0},checked:false},go={},all={},msg={};let draws=0;
  const el={one:{'.contribute':go,'.sureall':all},querySelectorAll:()=>[box]};
  ctx.wireScan(el,p,0,msg,()=>draws++);
  box.onchange();assert.equal(p.items[0].unsure,false);
  p.items[0].unsure=true;all.onclick();assert(p.items.every(it=>!it.unsure));
  assert.doesNotMatch(ctx.scanBar(p),/Not sure/);
  ctx.api=async()=>({error:'No internet'});await go.onclick();
  assert.match(msg.innerHTML,/No internet/);assert.equal(go.disabled,false);assert(!p.job);
  ctx.api=async(u,b)=>{ctx.sent.push(u,b.folder);return {ok:true,message:'Shared 2 titles'};};await go.onclick();
  assert.deepEqual([...ctx.sent],['/api/contribute','F']);assert.equal(p.job.current,'Shared');assert(draws>=3);
  console.log('contribute_ui ok');
})().catch(e=>{console.error(e);process.exit(1);});
