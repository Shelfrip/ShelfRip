// Timed refreshes redraw whole panels; keepView must keep open sections and scroll positions.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'../review.html'),'utf8');
// A tiny DOM: enough for viewKey/keepView (tags, ids, data-* attributes, siblings, open, scroll).
function el(tag,attrs={},kids=[],state={}){
 const n={tagName:tag.toUpperCase(),id:attrs.id||'',attributes:Object.entries(attrs).filter(([k])=>k!=='id').map(([name,value])=>({name,value})),
  children:[],parentElement:null,previousElementSibling:null,open:false,scrollTop:0,scrollLeft:0,...state};
 n.setChildren=ks=>{n.children=ks;ks.forEach((k,i)=>{k.parentElement=n;k.previousElementSibling=ks[i-1]||null;});};
 n.all=()=>n.children.flatMap(k=>[k,...k.all()]);
 n.querySelectorAll=sel=>n.all().filter(k=>sel==='*'||k.tagName===sel.toUpperCase());
 n.setChildren(kids);return n;
}
const win={scrollX:0,scrollY:900,scrollTo(x,y){this.scrollX=x;this.scrollY=y;}};
const ctx={window:win};vm.createContext(ctx);
vm.runInContext(html.slice(html.indexOf('function viewKey('),html.indexOf('function renderDrives(')),ctx);
// what renderDrives draws for a disc waiting for track choices: a title list and "expected tracks" sections
const panel=()=>[el('div',{'data-track-device':'D:'},[el('details',{},[el('summary')]),el('details',{},[el('summary')])]),
 el('details',{'data-tdev':'D:'},[el('div',{class:'tscroll'})]),el('pre')];
const root=el('section',{},panel());
const [choices,titles,log]=root.children;
choices.children[1].open=true;titles.open=true;titles.children[0].scrollTop=120;log.scrollTop=40;
ctx.keepView(root,()=>{root.setChildren(panel());win.scrollY=0;});  // a redraw closes everything and jumps to the top
const [c2,t2,l2]=root.children;
assert.equal(c2.children[0].open,false,'a closed section stays closed');
assert.equal(c2.children[1].open,true,'an open "expected tracks" section stays open');
assert.equal(t2.open,true);
assert.equal(t2.children[0].scrollTop,120,'the title list keeps its scroll position');
assert.equal(l2.scrollTop,40);
assert.equal(win.scrollY,900,'the page keeps its scroll position');
// a section you closed stays closed, even if the redraw draws it open
t2.open=false;
ctx.keepView(root,()=>root.setChildren(panel().map((n,i)=>(i===1&&(n.open=true),n))));
assert.equal(root.children[1].open,false);
// sections keyed by data-* follow their drive, not their position
const two=()=>[el('details',{'data-tdev':'D:'}),el('details',{'data-tdev':'E:'})];
const r2=el('section',{},two());r2.children[1].open=true;
ctx.keepView(r2,()=>r2.setChildren(two().reverse()));
assert.equal(r2.children[0].attributes[0].value,'E:');assert.equal(r2.children[0].open,true);assert.equal(r2.children[1].open,false);
console.log('keep_view_ui ok');
