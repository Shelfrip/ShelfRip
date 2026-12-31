// Review's Keep all, Skip all and Undo set every title, and Undo restores the choices from before.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'../review.html'),'utf8');
const ctx={Event,SERVER_NAME:'Plex',LIB_RIPPED:'E:\\Ripped'};vm.createContext(ctx);
vm.runInContext(html.slice(html.indexOf('const BULK_UNDO ='),html.indexOf('function card(')),ctx);
const plan=(...a)=>({kind:'movie',disc_label:'EXTRAS',items:a.map(action=>({action}))});
const actions=p=>p.items.map(it=>it.action).join(' ');
// the buttons a card draws, clickable: bulk buttons from bulkBar, and a Keep and a Skip per title
function wired(p){
  const el={changes:0,dispatchEvent(){this.changes++;},querySelectorAll(sel){return sel==='.bulkb'?this.bulk:this.act;}};
  const draw=()=>{
    el.bulk=[...ctx.bulkBar(p).matchAll(/<button class="bulkb" data-v="(\w+)" (disabled)?/g)].map(m=>({dataset:{v:m[1]},disabled:!!m[2]}));
    el.act=p.items.flatMap((it,j)=>['move','skip'].map(v=>({dataset:{j,v}})));
    ctx.wireKeep(el,p,draw);
  };
  draw();
  const find=v=>el.bulk.find(b=>b.dataset.v===v);
  return {el,find,click:v=>find(v).onclick(),set:(j,v)=>el.act.find(b=>b.dataset.j===j&&b.dataset.v===v).onclick()};
}
const p=plan('move','skip','skip'),ui=wired(p);
assert.match(ctx.bulkBar(p),/Keeping 1 of 3 titles/);
assert(!ui.find('undo'),'nothing to undo yet');
ui.click('move');
assert.equal(actions(p),'move move move');
assert.equal(ui.el.changes,1,'the disc is held for review, so it is not filed automatically');
assert(ui.find('move').disabled);assert(!ui.find('skip').disabled);
ui.click('skip');
assert.equal(actions(p),'skip skip skip');assert(ui.find('skip').disabled);
ui.click('undo');
assert.equal(actions(p),'move skip skip','back to before the first bulk click');
assert(!ui.find('undo'));
// a title changed by hand after a bulk click is kept: Undo no longer offers to overwrite it
ui.click('skip');ui.set(1,'move');
assert.equal(actions(p),'skip move skip');assert(!ui.find('undo'));
// naming the disc again replaces the titles, so an old Undo doesn't apply to them
ui.click('move');p.items=plan('skip','move').items;
assert.doesNotMatch(ctx.bulkBar(p),/data-v="undo"/);
assert.equal(ctx.bulkBar(plan('move')),'','one title needs no bulk buttons');
assert.match(ctx.bulkBar({...plan('move','move'),kind:'music'}),/Keeping 2 of 2 tracks/);
// both kinds of card draw the bar
assert.equal(html.split('${bulkBar(p)}').length,3);
console.log('bulk_keep_ui ok');
