"""Per-disc preference state survives polling but not a different disc."""
import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which('node'), 'requires Node for frontend tests')
class TrackSelectionUI(unittest.TestCase):
    def test_preferences_and_preview(self):
        subprocess.run(['node','-e',r'''
const assert=require('node:assert/strict'), vm=require('node:vm');
const html=require('node:fs').readFileSync('review.html','utf8');
new Function(html.match(/<script>([\s\S]*?)<\/script>/)[1]);
const ctx=vm.createContext({TRACK_PREFS:{},choosing:d=>d.state==='choosing',
  esc:s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;')});
vm.runInContext(html.slice(html.indexOf('function trackPrefs('),html.indexOf('function titleList(')),ctx);
const d={device:'/dev/sr0',label:'D1',state:'choosing',track_preferences:{track_filter_enabled:true,
  keep_audio_languages:'eng',keep_subtitle_languages:'none',keep_forced_tracks:true},titles:[{id:0,
  track_preview:[{keep:true,kind:'subtitle',language:'eng',description:'<Forced>',forced:true}]}]};
let out=ctx.trackChoices(d);
assert.match(out,/data-topt="keep_audio_languages" value="eng"/);
assert.match(out,/data-topt="keep_forced_tracks" checked/);
assert.match(out,/Keep: subtitle/);assert.match(out,/&lt;Forced>/);
ctx.trackPrefs(d).keep_audio_languages='eng,jpn';
assert.match(ctx.trackChoices({...d}),/value="eng,jpn"/);
assert.match(ctx.trackChoices({...d,label:'D2'}),/value="eng"/);
assert.equal(ctx.trackChoices({...d,state:'ripping'}),'');
'''], cwd=Path(__file__).resolve().parents[1], check=True)


if __name__ == '__main__':
    unittest.main()
