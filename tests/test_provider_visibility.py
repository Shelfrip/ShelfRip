"""Provider settings refresh Review without replacing unsaved assignments."""
from pathlib import Path
import shutil
import subprocess
import unittest


class ProviderVisibility(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node required for UI tests')
    def test_refresh_preserves_edits_and_tmdb_is_advanced(self):
        subprocess.run(['node', '-e', r'''
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');
const html=fs.readFileSync('review.html','utf8');
const edited={folder:'DISC',title:'Unsaved title',items:[{name:'Manual episode'}]};
let enabled={tmdb:true,anidb:false,tvdb:false}, redraws=0;
const ctx={ENABLED_PROVIDERS:{...enabled},discs:[edited],$:()=>({}),keepView:(root,draw)=>draw(),
  redraw:i=>{assert.equal(i,0);redraws++;},render:()=>assert.fail('Replaced review edits'),
  api:async()=>({enabled_providers:{...enabled},discs:[{folder:'DISC',title:'Old saved title'}]})};
vm.createContext(ctx);
vm.runInContext(html.slice(html.indexOf('async function load(keepEdits)'),html.indexOf('// ------------------------------------------------------------------ app tabs')),ctx);
vm.runInContext(html.slice(html.indexOf('const SET_GROUPS ='),html.indexOf('let SETS =')),ctx);
const tmdb=vm.runInContext('SET_GROUPS.flatMap(g=>g.items).find(i=>i[0]==="tmdb_enabled")',ctx);
assert.equal(tmdb[3].adv,1);
(async()=>{
  await ctx.load(true);assert.equal(redraws,0);
  enabled.anidb=true;await ctx.load(true);assert.equal(redraws,1);
  enabled.anidb=false;await ctx.load(true);assert.equal(redraws,2);
  assert.equal(ctx.discs[0],edited);
  assert.equal(edited.title,'Unsaved title');assert.equal(edited.items[0].name,'Manual episode');
})().catch(e=>{console.error(e);process.exitCode=1;});
'''], cwd=Path(__file__).resolve().parent.parent, check=True)


if __name__ == '__main__':
    unittest.main()
