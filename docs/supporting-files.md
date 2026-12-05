# TV supporting files

In **Settings → TV supporting files**, choose which files ShelfRip should add when
filing a confirmed TV match. All options are off initially. Existing files are kept.
The options apply to the actual filed video paths, including split episodes and
HandBrake outputs, and do not change names, episode numbering or library folders.

| Option | Files | Source |
| --- | --- | --- |
| Show and episode metadata | `tvshow.nfo`, `<episode>.nfo` | TMDB; ffprobe stream details when available |
| Show artwork | `poster.jpg`, `fanart.jpg`, `keyart.jpg` | TMDB or fanart.tv (key art uses a language-neutral poster when available) |
| Show artwork | `banner.jpg`, `thumb.jpg`, `clearlogo.png`, `clearart.png`, `characterart.png` | fanart.tv; TMDB can also supply a PNG logo |
| Season artwork | `season01-poster.jpg` | TMDB or fanart.tv |
| Season artwork | `season01-banner.jpg`, `season01-thumb.jpg`, `season01-fanart.jpg` | fanart.tv artwork associated with that season, when available |
| Episode thumbnails | `<episode>-thumb.jpg` | TMDB episode stills |
| Theme audio | `theme.mp3` | Plex's public TV theme service, matched by TVDB ID |
| External subtitles | `<episode>.eng.srt`, with `.forced`/`.sdh` when applicable | Your OpenSubtitles account |

Season artwork is placed in the **show folder**, not inside the season folder.
Specials use season zero (`season00-poster.jpg`), while their episode files stay
in the existing folder, such as `Specials`. Files missing from a provider are
reported as unavailable; ShelfRip does not make empty placeholders or substitute
an unrelated season's artwork.

A personal **fanart.tv API key** enables the additional artwork. Get one at
<https://fanart.tv/get-an-api-key/> and enter it in the supporting-files settings.
It is masked after saving and removed from diagnostic output. The feature uses
ShelfRip's existing TMDB access. Installations using the shared TMDB proxy need
the server update in this change to allow the TV images endpoint; a personal TMDB
key also works. No additional Python packages are needed.

Theme downloading does not need a Plex server or account. The service may not
have a theme for a particular show. Its TVDB identifier comes from the confirmed
TMDB show's external IDs; it is never treated as a TMDB identifier.

Subtitles are a separate opt-in from reference-subtitle matching. Configure your
OpenSubtitles credentials under **Names and lookups**, and choose a three-letter
language such as `eng` or `jpn`. Downloads count against your account's quota.
The download matches the confirmed episode, but the timing may differ from the
specific disc release: check playback. Multi-episode videos require manually
synchronized subtitles. Existing subtitles in the selected language are kept.

## Existing shows

Use **Fill missing files in existing shows** to process all configured TV libraries
without importing or re-ripping videos. Shows must already have a confirmed TMDB
ID in their directory name or `tvshow.nfo`. Conflicting IDs are reported for
correction. ShelfRip does not guess an identity from a title and then write
metadata over your collection.

The scan respects existing show/season folders and video filenames, ignores hidden
folders and extras, and skips symbolic links. **Replace supporting files…** is an
explicit alternative that asks before replacing selected metadata/artwork/subtitles.
It can discard custom artwork or NFO edits; video files are never replaced.
**Stop** ends the scan after the current request returns and keeps completed files.

Results list each file as written, kept, unavailable, or failed. A failed download
leaves an existing file intact and does not make filing fail. Filing results are
also recorded in the disc's `plan.json` and shown after filing.

NFOs preserve provider-qualified IDs and use the confirmed TMDB episode order.
Jellyfin supports one NFO block for each episode of a combined file. Current Kodi
requires splitting those videos for individual episode NFOs; ShelfRip reports that
case instead of generating an incompatible file. Plex's support for local NFOs
and individual artwork types differs from Jellyfin/Kodi; writing a sidecar does
not guarantee that a particular server consumes it.

## Provider references

- [tinyMediaManager's scrapers](https://www.tinymediamanager.org/docs/scrapers)
- [tinyMediaManager's theme source](https://gitlab.com/tinyMediaManager/tinyMediaManager/-/blob/devel/src/main/java/org/tinymediamanager/core/tvshow/tasks/TvShowThemeDownloadTask.java)
- [TMDB TV images](https://developer.themoviedb.org/reference/tv-series-images)
- [fanart.tv API](https://api.fanart.tv/)
- [Jellyfin NFO metadata](https://jellyfin.org/docs/general/server/metadata/nfo/)
- [Kodi episode NFOs](https://kodi.wiki/view/NFO_files/Episodes)

This integration uses the providers directly. It does not require tinyMediaManager
or use its application credentials.
