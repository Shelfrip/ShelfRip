# Provider priorities and remembered choices

**Settings → Names and lookups** has separate comma-separated search priorities for TV, anime
and movies. Use `tmdb`, `tvdb` and `anidb`, with the preferred provider first. Omit a provider to
exclude it from that profile's automatic search, or disable its lookups with its enable switch.
An empty priority list leaves that profile with no automatic search providers. Explicit selection
in Review can search any enabled, supported provider without changing the saved priority.

TV defaults to `tmdb,tvdb,anidb`, anime to `anidb,tvdb,tmdb`, and movies to `tmdb,anidb`.
TheTVDB currently supports series, not movie matching. AniDB and TheTVDB need their configured
client/API access; see [AniDB](anidb.md) and [TheTVDB](tvdb.md). Disabling TMDB also disables
TMDB-dependent lookups such as its artwork and episode metadata; it does not remove saved metadata.

## Search and review

Expand **Provider priority and saved choices** on a Review card. Choose TV, Anime or Movies and
search with **Use priority**, or explicitly select a provider. The search skips disabled providers
and falls back after an empty result or lookup failure. It stops at the first provider with results
and displays every attempted provider's outcome. It does not merge numbers or episode orders from
different databases. Search failures do not change the current match or the library.

**Review match** opens AniDB or TheTVDB's explicit mapping controls. For TMDB it builds a preview
before applying a new proposal. Check the complete names, types, destinations and splits: switching
TMDB matches rebuilds episode assignments. Audio-track edits, custom names for files that remain
extras, and split boundaries with a compatible part count are retained. Applying a preview saves
the plan, and the normal File button moves media. Changing the review invalidates the preview.

Priorities govern this Review search. Initial automatic naming still uses the existing planner;
if a new, unedited plan's preferred provider is not TMDB, it is held for provider review. This
prevents a provisional TMDB proposal from being automatically filed instead of the preferred match.
Anime classification is explicit through the Review profile or a remembered choice, not guessed
from a title's language or spelling. Artwork sources never silently change an episode order.

## Remembering a choice for subsequent discs

After applying/saving a match, choose the desired profile and click **Remember the saved match
for this disc set**. The panel displays the exact label family used to recognize subsequent discs.
For example, `NARUTO_S1_D1` and `NARUTO_S2_D3` share the `Naruto` family. The stored choice includes
the provider-qualified ID, title, episode order and profile, but no season, episode assignments,
file destinations or credentials. The same numeric ID in two providers remains a different match.

This is an explicit preference for a disc-label family, not an inferred universal mapping between
provider databases. Generic or missing labels cannot create a rule. Sets with colliding label
families need individual review.

If another disc of the same show has a differently named label, choose **Use an existing saved
choice** and then **Link this label to the selected choice**. The list includes the provider,
ID, episode order, profile and existing label families so you can distinguish similar titles.
Only link labels that you know belong to the same show or movie; titles and numeric IDs never
cause an automatic link. Linking leaves the current disc's match and file assignments unchanged.
Use **Load saved choice** to preview and review its mapping.

Linked labels share one choice. **Update the saved choice for all linked labels** uses the
match saved on the current disc to update the provider, ID, order and profile for every displayed
label family. Each disc still needs its own season and episode assignments. If choices change
in another tab, reopen the provider panel before trying again. Existing names, reviewed plans
and filed media are not rewritten by linking or updating a preference.

Future discs with that family show the saved choice. A different provisional match/order is held
for review. **Load saved choice** opens the remembered entry and selects its advertised order
where available; you still choose the new disc's season and assign its files. An unavailable
provider/order produces feedback instead of silently applying another identity or numbering scheme.
Existing reviewed names and filed media are not renamed by a preference change.

Saved choices and their linked labels can be inspected in Review or **Settings → Names and
lookups**. **Forget** removes only that label's link; the choice remains for other linked labels.
To give one label a different preference, forget its link before remembering or linking another
choice. Forgetting does not undo previous filing or automatically release a held disc. The local
`provider_preferences.json` file is included in the existing daily backups. If it cannot be read,
ShelfRip holds affected plans and reports the problem rather than overwriting the saved choices.
