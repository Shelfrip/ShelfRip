# AniDB identification in Review

AniDB is an optional source for anime titles, aliases and episode metadata. Enable it in
**Settings → Names and lookups**, then enter an HTTP API client name and version registered
with AniDB. There is no bundled ShelfRip client registration. Do not use another application's
client identity. AniDB account passwords are neither requested nor sent by this integration.
See [AniDB's HTTP API documentation](https://wiki.anidb.net/HTTP_API_Definition) for registration.

## Choosing an entry and assigning files

On a ripped disc's Review card, expand **Choose an AniDB anime entry**. Search by title,
alias or an exact numeric AniDB anime ID, and select the matching entry. Opening the panel
holds the disc for manual review. Check the entry and its episode list, then assign every
ripped file explicitly:

- `1` assigns regular episode 1; `S1` assigns AniDB special 1.
- `1,2` identifies a combined episode file. For an existing split, enter one code per part;
  its chapter boundaries are retained. A new split is not guessed by switching providers.
- Codes for credits, trailers, parodies and other records become named extras rather than
  being assigned invented regular episode numbers.
- `extra` keeps the file's custom name as an extra; `skip` leaves it out. A skipped file must
  be mapped before it can be kept again.

Choose **TV/anime** layout for multiple episodes. One AniDB entry is one library title:
regular episodes use `Season 1/S01E01…`, and S-prefixed specials use `Specials/S00E01…`.
This is a local filing convention for AniDB's episode categories, not a mapping to TMDB
seasons. Separate AniDB sequel/OVA entries are not silently combined. **Movie** layout
allows one regular episode as the feature, with other files assigned as extras or skipped.

**Preview names and destinations** shows the result before **Apply AniDB match** saves the
review plan. Applying does not move files; use the normal File button when satisfied. The
mapping replaces proposed episode names and removes derived metadata from the old provider,
while preserving audio-track edits, explicit extra names and existing split boundaries.
Further manual episode-name edits are possible, but numbering must refer to episodes in the
selected entry. AniDB plans always remain held for manual review.

## Identity and existing media

Folders include `[anidbid-N]`. The plan records the AniDB anime ID, episode codes and metadata
snapshot separately from TMDB; it never puts an AniDB ID into `tmdb_id`. That snapshot remains
in the filed record and supplies episode names without further requests. The same number in
TMDB is a different identity. Media-server matching depends on the server's anime agent/plugin;
these folder tags do not promise built-in AniDB support in every server.

Existing media is not automatically renamed or replaced. Duplicate checks use confirmed AniDB
folder IDs, and normal destination-collision checks still apply. There is no inferred mapping to
an existing TMDB/TVDB collection merely because the titles look alike. Correct AniDB selections
before filing: changing a filed entry through the TMDB correction flow is intentionally blocked.

TMDB-specific subtitle checks, artwork and shared-disc submissions are not used for AniDB
matches. AniDB metadata stays in the local plan; no misleading TMDB contribution is generated.
Review search priorities and remembered disc-set choices are described in [provider preferences](providers.md).
Cross-provider episode mappings remain explicit rather than inferred from matching numbers.

## Network use and troubleshooting

Search downloads AniDB's title index over HTTPS and caches it for seven days. Download attempts
are limited to once per day even after failure; entering an anime ID can bypass a missing title
index. Anime metadata uses AniDB's public HTTP API on port 9001 with the registered client name
and version, and is cached for 24 hours. That endpoint uses HTTP; no account credentials are sent.

Requests are serialized and separated by at least 2.1 seconds within the running ShelfRip instance.
The last request time and cooldown survive restarts. A ban, HTTP 403 or 429 pauses network requests
for 24 hours; other failures pause for one minute. Cached entries can still be used while requests
are paused. Other applications or machines sharing the same public IP must also respect AniDB's
limits; ShelfRip cannot coordinate their traffic. Do not repeatedly delete the cache to force requests.

Errors appear beside the search/mapping controls, and failed previews leave the saved plan intact.
If access fails, check the registered client, network access and AniDB availability, then allow the
cooldown to expire. The cache is in `anidb-cache` inside ShelfRip's data directory.
