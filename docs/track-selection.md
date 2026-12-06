# Audio and subtitle selection

In **Settings → Ripping**, turn on **Filter audio and subtitle tracks** and set the audio/subtitle languages to retain. Use comma-separated language codes such as `eng,jpn`; common aliases such as `en`, `ja`, `fra` and `deu` are accepted. An empty field keeps all languages. `none` in the subtitle field excludes full subtitles.

**Always keep known forced subtitles** is on by default. It keeps marked forced tracks in every language, even when the language or SDH rule would otherwise exclude them. Turn it off if those tracks should follow the other rules too. Commentary, audio-description and SDH preferences apply within the selected languages. These categories depend on flags and names; unlabelled tracks cannot reliably be identified.

Turn on **Review audio and subtitles before each rip** to pause after scanning. The drive card shows the default preferences and the expected tracks for each title. Change preferences, click **Update track preview**, then **Rip**. These overrides apply only to this disc. The existing title-selection setting also exposes the track controls while waiting.

Playback defaults are separate: **Default audio language**, full-subtitle language and automatic forced-subtitle playback choose which retained tracks play first. They do not remove tracks.

## How filtering works

MakeMKV first reads the disc using its existing settings. ShelfRip then uses MKVToolNix to copy selected tracks into a new MKV without re-encoding the video. Filtering applies only to tracks MakeMKV actually wrote; it cannot recover tracks omitted by a MakeMKV profile. It does not change global MakeMKV preferences, so independent drive jobs can use different selections.

Filtering needs `mkvmerge` and temporary free space for another copy of the current file. It checks the resulting track list and duration before replacing the original rip. A failure or cancellation preserves that file and prevents the disc from being automatically named/filed as successfully filtered. If no audio matches, the operation stops with an actionable error instead of producing a silent file. Preferences are recorded in `disc_info.json`, together with the retained streams; the original scan metadata remains available.

Excluded tracks must be ripped again to restore them. Turn filtering off to preserve MakeMKV output. HandBrake's separate track settings can still remove tracks later when re-encoding is enabled; use **Keep every audio and subtitle track when encoding** to retain this selection.

Implementation reference: [mkvmerge track-selection options and exit codes](https://mkvtoolnix.download/doc/mkvmerge.html). This applies to video discs, not audio CDs.
