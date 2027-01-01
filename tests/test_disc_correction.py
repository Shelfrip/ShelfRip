"""Drive cards expose a real Review action only when review is available."""
from pathlib import Path
import shutil
import subprocess
import unittest
ROOT=Path(__file__).resolve().parent.parent
class DiscCorrection(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'),'Node is needed for UI tests')
    def test_drive_states(self):
        subprocess.run(['node','-e',r'''
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');
const html=fs.readFileSync('review.html','utf8');
const c=vm.createContext({esc:String,poster:()=>'<div></div>',ring:()=>'',pctOf:()=>0,stateText:()=>'',titleList:()=>'',trackChoices:()=>'',discNumberText:()=>'',discNumberSource:()=>'',choosing:()=>false,isScan:()=>false,canShare:()=>false});
vm.runInContext(html.slice(html.indexOf('function driveCard('),html.indexOf('function queueCards(')),c);
const d={loaded:true,device:'/dev/sr0',label:'DISC',rip_label:'DISC',match:{title:'Guess',kind:'movie',folder:'DISC__1'}};
for(const state of [{ripping:true},{}, {filing:{pct:10}}, {filed:true}]) {
  const card=c.driveCard({...d,...state});
  assert(!card.includes('data-notthis'));
  assert(!card.includes('Review now'));
}
const busy=c.driveCard({...d,ripping:true});
assert(busy.includes('Once the rip finishes'));
assert(busy.includes('Cancel rip'));
const ready=c.driveCard({...d,already:true});
assert(ready.includes('data-review="DISC__1"'));
assert(ready.includes('Review now'));
assert(!ready.includes('Once the rip finishes'));
'''],cwd=ROOT,check=True)
if __name__=='__main__':unittest.main()
