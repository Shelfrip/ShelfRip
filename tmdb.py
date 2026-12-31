"""TMDB client, caching, retries and direct/shared credential selection."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request

import paths

class TMDB:
    BASE = "https://api.themoviedb.org/3"

    def __init__(self, key: str, base: str = ""):
        """key: your own TMDB key. base: the Shelfrip server's /v1/tmdb, which adds its key (no key here)."""
        self.key = key.strip()
        self.base = base.rstrip("/") or self.BASE
        self.shared = bool(base)
        self.cache: dict[str, dict] = {}

    def _request(self, path: str, params: dict, attempts: int = 4) -> dict:
        """Send one TMDB request, retrying dropped connections and busy answers.

        Args:
            path: The TMDB path, such as "/movie/603".
            params: Query parameters. The API key is added here when it isn't a v4 token.
            attempts: How many times to try before giving up.

        Returns:
            The decoded JSON answer.

        NOTES:
            1. Raises urllib.error.HTTPError or URLError when TMDB can't be reached or refuses.
        """
        # Error Handling
        attempts = max(1, int(attempts))

        # Choose How To Send The Key
        params = dict(params)
        headers = {"Accept": "application/json", "User-Agent": paths.USER_AGENT}  # Cloudflare (the shared key) refuses Python's default agent.
        if self.shared:
            pass
        elif self.key.startswith("eyJ"):  # A v4 "Read Access Token".
            headers["Authorization"] = f"Bearer {self.key}"
        else:
            params["api_key"] = self.key
        url = f"{self.base}{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")

        # Return A Cached Answer When There Is One
        if url in self.cache:
            return self.cache[url]

        # Ask TMDB, Waiting A Moment And Trying Again On A Dropped Connection Or A Busy TMDB
        req = urllib.request.Request(url, headers=headers)
        for attempt in range(attempts):
            last = attempt == attempts - 1
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    data = json.loads(r.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                if exc.code not in (429, 500, 502, 503, 504) or last:
                    raise
                wait = float(exc.headers.get("Retry-After") or 0) if exc.code == 429 else 0
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
                if last:
                    raise
                wait = 0
            time.sleep(max(wait, 2 ** attempt))
        self.cache[url] = data
        return data

    def get(self, path: str, **params) -> dict:
        return self._request(path, params)

    def check(self) -> None:
        """Ask TMDB once whether this key (or the shared one) works, without retrying or caching.

        Returns:
            None when TMDB accepts the key.

        NOTES:
            1. Raises urllib.error.HTTPError (401 bad key, 429 busy, 503 shared key unavailable)
               or another error when TMDB can't be reached. health.tmdb_check turns these into
               the Settings message.
        """
        self._request("/configuration", {}, attempts=1)

    def search(self, kind: str, query: str) -> list[dict]:
        if not query:
            return []
        return self.get(f"/search/{kind}", query=query, include_adult="false").get("results", [])

    def movie(self, mid: int) -> dict:
        return self.get(f"/movie/{mid}")

    def tv(self, tid: int) -> dict:
        return self.get(f"/tv/{tid}")

    def season(self, tid: int, n: int) -> dict:
        try:
            return self.get(f"/tv/{tid}/season/{n}")
        except Exception:
            return {"episodes": []}


def own_tmdb_key(cfg: dict) -> str:
    key = str(cfg.get("tmdb_api_key") or "").strip()
    return "" if "paste" in key.lower() else key


def shared_tmdb_url(cfg: dict) -> str:
    """The Shelfrip server's TMDB address, when you have no key of your own and haven't turned it off."""
    base = str(cfg.get("community_url") or paths.COMMUNITY_URL or "").rstrip("/")
    return f"{base}/v1/tmdb" if base and cfg.get("shared_tmdb", True) else ""


def tmdb_for(cfg: dict) -> "TMDB | None":
    """Your own TMDB key if you added one, else Shelfrip's shared key, else None (names from disc labels only)."""
    if not cfg.get("tmdb_enabled", True):
        return None
    key = own_tmdb_key(cfg)
    if key:
        return TMDB(key)
    url = shared_tmdb_url(cfg)
    return TMDB("", base=url) if url else None
