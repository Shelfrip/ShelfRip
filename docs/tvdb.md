# TheTVDB matching and episode orders

TheTVDB is an optional TV-series metadata provider in Review. Enable it in **Settings → Names
and lookups**, supply your own authorised API key, and supply a subscriber PIN only when that
key type requires one. No key is bundled. API licensing/subscription requirements depend on
your arrangement with TheTVDB; see [API information](https://thetvdb.com/api-information).
Metadata is [provided by TheTVDB](https://thetvdb.com/).

The key and PIN use ShelfRip's existing secret settings controls: their values are not returned
to the settings page or included in diagnostic/fixture exports. They are stored in the local
settings file, like the existing API keys; this does not add keyring storage for API keys. Login
tokens remain in memory and are not written to the metadata cache. No account password is needed.

## Review workflow

1. Expand **Choose a TheTVDB series and episode order** on the disc's Review card. This holds
   the disc for manual review. Search by title or a numeric TheTVDB series ID.
2. Select the series, then an available episode order and a season. Orders are taken from the
   series metadata: aired, DVD, absolute or an advertised alternate order. There is no automatic
   substitution if the chosen order is unavailable or has no episodes.
3. Load the episodes and check their names. The list includes the selected season and Season 0
   specials. Enter codes such as `S02E01` or `S00E01` for each ripped file. Use `extra` to retain
   its custom extra name, or `skip` to leave it out. Combined files need consecutive codes in the
   same season; existing splits need one code per part and retain their chapter boundaries.
4. Preview the names and destinations, then apply the match. Applying only saves the review
   plan. The normal **File** action moves the videos after the usual collision checks.

Switching series or order clears proposed episode assignments rather than assuming that the
same numbers describe the same episodes. Audio edits, extra names, split boundaries and read-error
warnings are preserved. If the metadata changes between preview and apply, another preview is
required. Further numbering edits must refer to episodes in the saved metadata; choose another
season through the provider panel rather than editing the plan's season independently.

Regular episodes retain the season/episode numbers returned for the selected order; specials use
`Specials/S00E…`. Absolute-order numbering also follows the API response, without guessing how to
convert it to aired or DVD seasons. One review plan selects one regular season plus its specials.
Choose the same provider/order in the media server: folder names alone cannot configure a server's
agent or display order. API data and available orders vary by series; an advertised order can still
fail to return usable episodes.

## Identity and existing media

Folders include `[tvdbid-N]`. The plan and filed record retain the provider-qualified series ID,
selected order, episode IDs/codes and metadata snapshot. TheTVDB IDs are never placed in `tmdb_id`,
and the same numeric ID from TMDB or AniDB cannot match a TheTVDB folder.

Nothing automatically renames existing media or converts its order. Ordinary destination-collision
checks remain in force. Episode numbers alone do not trigger automatic duplicate skipping for
TheTVDB plans: an existing folder's ID does not establish which order its files use. Review existing
copies manually before filing. TMDB-specific artwork, subtitle identification and shared-disc submissions
are not used for these plans, and the TMDB correction flow cannot refile a TheTVDB entry. This
integration covers series metadata; it does not add TheTVDB movie matching or supporting-file downloads.

Review search priorities, visible fallbacks and remembered disc-set choices are described in
[provider preferences](providers.md). Cross-provider episode mappings remain explicit; one
provider's season/episode numbers are never assumed equivalent to another's.

## Network behavior and validation

Requests use [TheTVDB v4 API](https://thetvdb.github.io/v4-api/) over HTTPS, with bounded response
sizes and 30-second timeouts. Metadata is cached for 24 hours, separately for each credential pair.
Pagination stays on the configured API origin; response links are never followed as arbitrary URLs.
An expired session is refreshed once. Rate-limit responses persist a cooldown (at least one minute,
honoring a numeric `Retry-After` up to one day), while cached metadata remains usable. Incomplete,
conflicting or missing episode numbering produces an error without applying a partial mapping.

The integration is tested with local v4-shaped fixtures, including pagination, unavailable orders,
authentication failures, rate limits, explicit mappings and temporary-file filing. Live API access
has not been validated with a registered key. No credentials or real library changes are required
to run the tests.
