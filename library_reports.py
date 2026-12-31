"""Library completeness, duplicate formats and media-server audit reports."""
from __future__ import annotations

import time

import identify
import naming


def report_expected_episodes(tmdb, tid: str, today=None, why_no_id: str = "") -> tuple[dict, list[str]]:
    """Known aired episode numbers, with explicit limitations instead of silent failures."""
    import datetime as dt
    today = today or dt.date.today()
    if not tid:
        why = f" ({why_no_id})" if why_no_id else ""
        return {}, [f"No confirmed TMDB ID in the folder name or tvshow.nfo{why}. Only gaps between local episodes could be checked; entire missing seasons could not be checked."]
    if not tmdb:
        return {}, ["TMDB is unavailable. Entire missing seasons could not be checked."]
    try:
        seasons = tmdb.tv(int(tid)).get("seasons")
        if not isinstance(seasons, list) or not seasons:
            raise ValueError("No season metadata")
    except Exception:
        return {}, ["Could not load the show's seasons from TMDB. Entire missing seasons could not be checked; try rebuilding the report."]
    expected, notes = {}, []
    for season in seasons:
        sn = season.get("season_number")
        if not isinstance(sn, int) or sn <= 0:
            continue  # Specials do not count towards completeness.
        try:
            episodes = tmdb.season(int(tid), sn).get("episodes")
            if not isinstance(episodes, list) or not episodes:
                raise ValueError("No episode metadata")
            aired, unknown = set(), False
            for ep in episodes:
                number = ep.get("episode_number")
                if not isinstance(number, int) or number <= 0:
                    unknown = True
                    continue
                try:
                    date = dt.date.fromisoformat(ep.get("air_date") or "")
                except (TypeError, ValueError):
                    unknown = True
                    continue
                if date <= today:
                    aired.add(number)
            expected[sn] = aired
            if unknown:
                notes.append(f"Season {sn}: episodes with unknown air dates or numbers were excluded; completeness could not be fully checked.")
        except Exception:
            notes.append(f"Season {sn}: episode metadata could not be loaded. Only gaps between local episodes could be checked; try rebuilding the report.")
    return expected, notes


def report_season_rows(have_by_season: dict, expected: dict) -> list[dict]:
    rows = []
    for sn in sorted(set(have_by_season) | set(expected)):
        have = have_by_season.get(sn, {})
        nums = sorted(have)
        total = len(expected[sn]) if sn in expected else None
        missing = (sorted(expected[sn] - set(have)) if sn in expected else
                   [n for n in range(nums[0], nums[-1] + 1) if n not in have] if nums else [])
        if total and not nums:
            missing = None  # All known aired episodes of this season are absent.
        if sn == 0:
            missing = []
        multi = sorted(n for n, formats in have.items() if len(formats) > 1)
        if missing or missing is None or multi:
            rows.append({"season":sn, "have":len(nums), "total":total, "missing":missing, "multi":multi})
    return rows



def report_media_server(cfg: dict) -> dict:
    """Only query an integration that belongs to the selected media server."""
    if naming.server(cfg) != "plex":
        return {"unsupported": True, "server_name": naming.server_name(cfg)}
    import plex
    try:
        return plex.audit(cfg)
    except Exception as exc:
        return {"error": str(exc)}


class LibraryReport:
    """Mutable report snapshot shared with the HTTP adapter."""

    def __init__(self):
        self.state = {"state": "none"}

    def build(self, *, library, cfg: dict, tmdb) -> None:
        """Episode gaps, titles owned in several formats, and what Plex hasn't matched right."""
        import re as _re
        self.state.clear()
        self.state.update(state="running", step="Reading the library folders")
        try:
            lib = library(refresh=True)
            rank = lambda f: identify.quality_rank(f, cfg)
            movies: dict[str, list[dict]] = {}
            for m in lib["movies"]:
                key = f"tmdb-{m['id']}" if m["id_src"] == "tmdb" else f"{m['norm']}|{m['year']}"
                movies.setdefault(key, []).append(m)
            dup_movies = [{"title": v[0]["title"], "year": v[0]["year"],
                           "formats": sorted({x["format_folder"] for x in v}, key=rank, reverse=True)}
                          for v in movies.values() if len({x["format_folder"] for x in v}) > 1]
            shows: dict[str, dict] = {}
            for sh in lib["shows"]:
                tid, why = (str(sh["id"]), "") if sh["id_src"] == "tmdb" else identify.nfo_tmdb_lookup(sh["folder"] / "tvshow.nfo")
                if why:
                    print(f"  ! {sh['folder_name']}: no TMDB ID, because {why}")
                key = f"tmdb-{tid}" if tid else f"{sh['norm']}|{sh['year']}"
                e = shows.setdefault(key, {"title": sh["title"], "year": sh["year"], "id": tid,
                                           "eps": {}, "formats": set(), "why": why})
                e["formats"].add(sh["format_folder"])
                try:
                    files = [f for f in sh["folder"].rglob("*") if f.suffix.lower() in identify.VIDEO_EXT]
                except OSError:
                    files = []
                for f in files:
                    m = _re.search(r"s(\d{1,2})e(\d{1,3})(?:-e(\d{1,3}))?", f.name, _re.I)
                    if not m:
                        continue
                    s_, a = int(m.group(1)), int(m.group(2))
                    for ep in range(a, int(m.group(3) or a) + 1):
                        e["eps"].setdefault(s_, {}).setdefault(ep, set()).add(sh["format_folder"])
            self.state["step"] = "Checking episode counts on TMDB"
            tv_rows = []
            for n, e in enumerate(sorted(shows.values(), key=lambda x: x["title"].lower()), 1):
                self.state["step"] = f"Checking episode counts on TMDB ({n} of {len(shows)})"
                expected, notes = report_expected_episodes(tmdb, e["id"], why_no_id=e["why"])
                seasons = report_season_rows(e["eps"], expected)
                if seasons or notes or len(e["formats"]) > 1:
                    tv_rows.append({"title": e["title"], "year": e["year"], "formats": sorted(e["formats"], key=rank, reverse=True),
                                    "seasons": seasons, "notes": notes})
            self.state["step"] = "Checking the media-server integration"
            audit = report_media_server(cfg)
            self.state.update(state="done", built=time.strftime("%Y-%m-%d %H:%M"), dup_movies=dup_movies, tv=tv_rows,
                          plex=audit, counts={"movies": len(movies), "shows": len(shows)})
        except Exception as exc:
            self.state.update(state="error", error=str(exc))
