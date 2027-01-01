const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'../review.html'),'utf8');
new Function(html.match(/<script>([\s\S]*?)<\/script>/)[1]);
const ctx={Number,Event,discs:[],LIBS:[],SERVER_NAME:'Jellyfin',
  providerPanel:()=>'',tvdbPanel:()=>'',anidbPanel:()=>'',trackChoices:()=>'',poster:()=>'',pctOf:()=>0,stateText:()=>'',titleList:()=>'',choosing:()=>false,isScan:()=>false,canShare:()=>false,
  confChip:()=>'',xpOf:()=>0,epRange:()=> 'Season 1',filesOf:()=>0,autoLine:()=>'',subLine:()=>'',liveWarnings:()=>[]};
vm.createContext(ctx);
vm.runInContext(html.slice(html.indexOf('const esc ='),html.indexOf('const safe =')),ctx);
vm.runInContext(html.slice(html.indexOf('function discNumberText('),html.indexOf('function filingCard(')),ctx);
vm.runInContext(html.slice(html.indexOf('function driveCard('),html.indexOf('function renderDrives(')),ctx);
const plan={kind:'tv',title:'Naruto',season:1,items:[],disc_number:2,disc_number_source:'label',disc_number_confirmed:false};
ctx.discs=[plan];
assert(ctx.queueCards().includes('Naruto · Season 1 · Disc 2 (guess)'));
assert(ctx.queueCards().includes('Guessed from the volume label'));
assert(ctx.card(plan,0).includes('disc-number-save'));
assert(ctx.card(plan,0).includes('Disc 2 (guess)'));
const drive={loaded:true,label:'Naruto_D2',match:plan,disc_number:2,disc_number_source:'database'};
assert(ctx.driveCard(drive).includes('Disc 2 (guess)'));
assert(ctx.driveCard(drive).includes('Guessed from the database disc name'));
assert(!ctx.driveCard({...drive,loaded:false}).includes('Disc 2'));
assert.equal(ctx.discNumberText({...plan,disc_number:null}),'');
assert.equal(ctx.discNumberText({...plan,disc_number:'<script>'}),'');

(async()=>{
  const button={},input={value:'3'},msg={},p={...plan,folder:'DISC',items:[{name:'Manual name',episode:6}]};
  let redraws=0,calls=0;
  ctx.$=selector=>selector==='.disc-number-save'?button:input;
  ctx.api=async(url,body)=>{
    calls++;
    assert.equal(url,'/api/discnumber');assert.equal(body.number,'3');
    return {disc_number_info:{disc_number:3,disc_number_source:'user',disc_number_confirmed:true}};
  };
  ctx.wireDiscNumber({dispatchEvent(){}},p,msg,()=>redraws++);
  await button.onclick();
  assert.equal(redraws,1);assert.equal(p.disc_number,3);assert(p.hold);
  assert.equal(p.items[0].name,'Manual name');assert.equal(p.items[0].episode,6);
  assert.equal(ctx.discNumberText(p),'Disc 3');
  input.value='2.5';await button.onclick();assert.equal(calls,1);assert(msg.textContent.includes('1–999'));
  input.value='4';ctx.api=async()=>{throw new Error('Cannot save');};
  await button.onclick();assert.equal(p.disc_number,3);assert.equal(msg.textContent,'Cannot save');assert.equal(button.disabled,false);
  console.log('Disc number renderers and correction flow passed.');
})().catch(e=>{console.error(e);process.exitCode=1;});
