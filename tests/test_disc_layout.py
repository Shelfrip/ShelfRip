"""Exercise the actual renderers, including narrow-layout disclosure contents."""
import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which('node'), 'Node is needed for UI renderer tests')
class DiscLayout(unittest.TestCase):
    def test_details_preserve_tracks_paths_and_selection(self):
        subprocess.run(['node', '-e', r'''
const assert = require('node:assert/strict'), vm = require('node:vm');
const html = require('node:fs').readFileSync('review.html', 'utf8');
new Function(html.match(/<script>([\s\S]*?)<\/script>/)[1]);
const ctx = vm.createContext({esc: s => String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;'),
  choosing: d => d.choose, picksOf: () => new Set([0]), gb: n => n + ' GB', OPENT: new Set(), OPEN_TRACKS: new Set()});
for (const [start,end] of [['function titleList(', 'function driveCard('], ['function destinationLine(', 'function card('], ['function audioLine(', 'const filesOf']])
  vm.runInContext(html.slice(html.indexOf(start), html.indexOf(end)), ctx);
const d = {device:'/dev/sr0',label:'DISC',rip_label:'DISC',choose:true,titles:[
  {id:0,length:'0:23:55',size:1.6,audio:['English','Japanese','Commentary <test>'],subtitles:['English forced','Japanese SDH']},
  {id:1,length:'0:01:00',skip:'short extra'}]};
let out = ctx.titleList(d);
assert.match(out,/data-pall=/); assert.match(out,/data-pid="0" checked/);
assert.match(out,/data-pid="1"  aria/); assert.match(out,/Japanese SDH/);
assert.match(out,/Commentary &lt;test>/); assert.match(out,/short extra/);
assert.doesNotMatch(out,/<th>Audio/);
ctx.OPEN_TRACKS.add(JSON.stringify([d.device,d.label,0]));
assert.match(ctx.titleList(d),/open><summary>Title 0: tracks/);
d.choose=false; assert.doesNotMatch(ctx.titleList(d),/data-pid=/);
d.rip_label='OLD'; assert.equal(ctx.titleList(d),'');
const path = '/media/shows/Show (2002)/Season 1/Show - S01E01.mkv';
out = ctx.destinationLine(path);
assert.match(out,/<summary>Show - S01E01.mkv<\/summary>/); assert.ok(out.includes(path));
assert.match(ctx.destinationLine('C:\\Shows\\Episode.mkv'), /<summary>Episode.mkv/);
out = ctx.audioLine({audio:[{desc:'English'},{desc:'Japanese',commentary:true,name:'Director'}]},0);
assert.match(out,/<summary>2 audio tracks/); assert.match(out,/trkname/);
assert.match(out,/Japanese/); assert.equal(ctx.audioLine({audio:[],action:'move'},0),'');
'''], cwd=Path(__file__).resolve().parents[1], check=True)


if __name__ == '__main__':
    unittest.main()
