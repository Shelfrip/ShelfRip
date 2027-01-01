# Helping with Shelfrip

Thanks for wanting to help. You don't need to write code to make Shelfrip better.

## Without writing code

- **File discs with sharing on.** Every disc you file teaches the shared disc database what's on it,
  so the next person's rip of the same disc is named right first time. It's in Settings, and you
  were asked during setup.
- **Share discs you've already ripped.** Put one in and click **Share without ripping** on its drive
  card. It takes a minute or two, needs no disk space and doesn't touch your library.
- **Report wrong names.** If Shelfrip picked the wrong movie, put episodes in the wrong order or
  named an extra wrong, [tell us which disc](https://github.com/Shelfrip/ShelfRip/issues/new?template=1-wrong-name.yml).
  These are the most useful reports there are.
- **Send feedback.** The **Feedback** button at the top of the Shelfrip window needs no account.
- **Add your discs to [TheDiscDB](https://thediscdb.com/).** Shelfrip uses it to name extras, so
  every disc added there helps every Shelfrip user too.
- **Hang out on the [Discord](https://discord.gg/NZYd8VJkgP).** Answer someone's setup question, or share results when a
  test build goes out in #testing.
- **Tell someone.** A post in your Plex, Jellyfin or disc-collecting community helps more than you'd think.

## Writing code

Shelfrip is plain Python 3.10+ with only the standard library, and a single-page interface in
`review.html`.

```
python app.py              # run it
python tests\run_all.py    # run the tests
```

`tests/record.py` starts Shelfrip in a throwaway folder, which is handy for trying changes without
touching your own settings and shelf.

A quick map of the code:

| File | What it does |
|---|---|
| `app.py` | Application assembly and startup |
| `web.py` | HTTP routes, local server and port selection |
| `desktop_lifecycle.py` | Tray menus, restart and orderly shutdown |
| `updates.py` | Release checks and update installation |
| `diagnostics.py` | Redacted support archives |
| `ripper.py` | Drive monitoring, rip admission and review coordination |
| `settings.py` | Settings schema, validation and persistence |
| `notifications.py` | Desktop and phone notification delivery |
| `disc_lookup.py` | Disc identification before ripping and library ownership checks |
| `rip_progress.py` | Filed totals, free space and active rip progress |
| `setup_checks.py` | Installation and library-folder readiness checks |
| `library_reports.py` | Library completeness, duplicate formats and media-server reports |
| `rip_all.py` | Drive discovery, rip orchestration and CLI |
| `makemkv.py`, `drive_locks.py` | MakeMKV protocol/execution and cross-process drive locks |
| `identify.py` | Classifies discs and plans movie/TV titles and extras |
| `tmdb.py`, `library_index.py` | TMDB access and existing-library locations, identities and copies |
| `extras.py`, `discdb.py`, `crosscheck.py` | Naming extras, recognising known discs, and second opinions from other databases |
| `review.py`, `filing_io.py` | Review/job coordination and verified media transfers |
| `community.py`, `server/` | The shared disc database: the client and the Cloudflare Worker |
| `leaderboard.py`, `server/leaderboard.js`, `site/leaderboard.html` | The opt-in public leaderboard: the client, the server side and the page |
| `contribute.py` | Sharing a disc with the database without ripping it |
| `naming.py`, `paths.py` | File names for each media server, and where Shelfrip keeps its own files |
| `plex.py` | Asking Plex to scan new files and checking it matched them |
| `split.py` | Splitting TV discs by chapter with MKVToolNix |
| `music.py`, `music_metadata.py`, `flac.py` | Music CD workflow, MusicBrainz metadata and FLAC container IO |
| `subcheck.py`, `subtitle_decode.py` | Subtitle-based identification checks and subtitle decoding/OCR |
| `catalog.py`, `progress.py` | Your disc history, and XP, ranks, streaks, goals and badges |
| `health.py`, `tidy.py` | Spotting problems early, and keeping the rip folder clean |
| `desktop.py`, `windows_picker.py`, `launcher.py` | Desktop integration, Windows file dialogs and executable entry point |
| `review.html` | The whole interface |

The service modules do not import `app`. The application supplies configuration, library
lookups, review operations and desktop callbacks where needed. `web.py` extends the Review
HTTP handler and receives its application services explicitly. `desktop_lifecycle.py` owns
the ripper reference, tray and shutdown state. Progress caches and library-report state
belong to service instances created by `app.py`; HTTP handlers use those same instances.
Settings writes remain inside the application's configuration lock, followed by reloading
Review and waking the ripper.

The extracted implementation modules do not import their coordinating modules (`identify`,
`rip_all`, `review`, `music`, `subcheck` or `desktop`). Existing entry points are re-exported
where needed. `rip_all` supplies the live process/status dictionaries, `review` supplies
configuration and cancellation callbacks to file transfers, and `desktop` supplies picker
owner windows. Keep these dependencies explicit instead of copying mutable runtime state.

When adding a runtime module, include it in `runtime_modules.json`, the shared manifest for
`build_installer.py` and `build_linux.py`. Both builders read it from the source being packaged.
The service tests build and import an isolated Linux archive to catch missing bundled modules.

Before a pull request:

1. Open an issue first for anything bigger than a small fix, so we can agree on the approach.
2. Keep to the standard library. Shelfrip ships as a small installer with nothing to install.
3. Run `python tests\run_all.py`. The same tests run on Windows and Linux for every pull request.
4. If you change how something is named, say which discs you tried it on.

By contributing, you agree your work is released under the [MIT License](LICENSE.txt).

## Commit and pull request titles

Use [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) for commits and PR titles:

- `feat: add brrr notifications`
- `fix(linux): handle an unavailable optical drive`
- `docs: explain library configuration`
- `feat(api)!: remove the old notification endpoint`

Supported types are `feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`,
`ci`, `chore` and `revert`. A scope is optional; use letters, digits, dots, underscores,
slashes or hyphens, such as `linux` or `ui/review`. Write a short description after `: `.

The **Conventional PR title** check runs when a PR is opened, edited, updated or reopened.
PRs are intended to be squash merged, with the **Pull request title and description**
option, so each PR produces one Conventional Commit in the release history. Before
merging, check that the final squash title still matches the validated PR title.

For breaking changes, use `!` in the title and describe the change and migration in a
`BREAKING CHANGE: ...` paragraph in the PR description. Keep that paragraph in the squash
commit body. `feat` produces a minor release, `fix` and `perf` produce a patch release,
and breaking changes produce a major release. Documentation and maintenance changes
normally wait for the next releasable change.

See [release maintenance](docs/releases.md) for the required repository settings and
release-please setup. Existing commit history does not need rewriting.
