-- Shelfrip community disc database (Cloudflare D1).
-- Apply with: npx wrangler d1 execute shelfrip --remote --file=schema.sql
-- then each file in migrations/ (Deploy Database.bat does both; a migration that's already in is skipped).

-- One row per disc per install: what that person filed. Filing the same disc again replaces it.
CREATE TABLE IF NOT EXISTS submissions (
  id          INTEGER PRIMARY KEY,
  disc_key    TEXT NOT NULL,     -- "h:<content hash>" (TheDiscDB-compatible fingerprint) or "s:<title signature>"
  alt_key     TEXT,              -- the signature key too, when disc_key is a hash
  install     TEXT NOT NULL,     -- salted hash of the app's random install id (never the id itself)
  created     INTEGER NOT NULL,  -- unix seconds
  app_version TEXT,
  format      TEXT,
  disc_label  TEXT,
  disc_name   TEXT,
  kind        TEXT,              -- movie | tv
  title       TEXT,
  year        TEXT,
  tmdb_id     TEXT,
  imdb_id     TEXT,
  season      INTEGER,
  titles      TEXT NOT NULL,     -- JSON list of titles, with their tracks (see worker.js: cleanTitle)
  hidden      INTEGER NOT NULL DEFAULT 0,
  accepted    INTEGER NOT NULL DEFAULT 0,  -- 1: every title filed just as our answer showed it (half a vote)
  proposed    TEXT,                        -- what Shelfrip suggested: {} = same match, else {kind,title,year,tmdb_id,season}; NULL = older app
  UNIQUE (disc_key, install)
);
CREATE INDEX IF NOT EXISTS submissions_alt ON submissions(alt_key);
CREATE INDEX IF NOT EXISTS submissions_install ON submissions(install);
CREATE INDEX IF NOT EXISTS submissions_created ON submissions(created);

-- Installs an admin has blocked (their submissions are hidden and new ones refused).
CREATE TABLE IF NOT EXISTS blocked (install TEXT PRIMARY KEY, why TEXT, at INTEGER);

-- Daily counters for rate limits. key is a salted hash (install or IP), never the raw value.
CREATE TABLE IF NOT EXISTS limits (key TEXT NOT NULL, day TEXT NOT NULL, n INTEGER NOT NULL, PRIMARY KEY (key, day));

-- Answers an admin has fixed for a disc: shown instead of the vote.
CREATE TABLE IF NOT EXISTS locks (disc_key TEXT PRIMARY KEY, answer TEXT NOT NULL, at INTEGER);

-- "This disc is not <answer>": sent when someone was given a shared answer and changed it, or
-- re-matched a disc after filing. Each report counts against that answer (one per install per disc).
CREATE TABLE IF NOT EXISTS reports (
  id       INTEGER PRIMARY KEY,
  disc_key TEXT NOT NULL,
  alt_key  TEXT,
  install  TEXT NOT NULL,
  created  INTEGER NOT NULL,
  kind     TEXT,
  tmdb_id  TEXT,
  season   INTEGER,
  better   TEXT,               -- JSON {kind, title, year, tmdb_id, season}: what they filed instead
  UNIQUE (disc_key, install, kind, tmdb_id, season)
);
CREATE INDEX IF NOT EXISTS reports_alt ON reports(alt_key);

-- Feedback sent from the app's Feedback button.
CREATE TABLE IF NOT EXISTS feedback (
  id       INTEGER PRIMARY KEY,
  created  INTEGER NOT NULL,
  install  TEXT NOT NULL,      -- salted hash, as above
  kind     TEXT,               -- idea | problem | other
  title    TEXT,
  body     TEXT,
  contact  TEXT,               -- only if they chose to give an email for a reply
  app_version TEXT,
  os       TEXT,
  done     INTEGER NOT NULL DEFAULT 0,
  logs     TEXT                -- the latest rips' logs, if they chose to send them (gzip, base64)
);
CREATE INDEX IF NOT EXISTS feedback_created ON feedback(created);

-- The opt-in public leaderboard (leaderboard.js). Not linked to the tables above in any way.
CREATE TABLE IF NOT EXISTS leaderboard (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,  -- public, for the page's Report button; never reused
  key         TEXT NOT NULL UNIQUE,   -- salted hash of the entry's own random key (not the install id)
  name        TEXT NOT NULL,
  name_key    TEXT NOT NULL UNIQUE,   -- the nickname without case, accents, spaces or punctuation
  xp          INTEGER NOT NULL,       -- the last accepted totals, as the app counted them
  discs       INTEGER NOT NULL,
  month       TEXT NOT NULL,          -- YYYY-MM the next two are for
  month_xp    INTEGER NOT NULL,
  month_discs INTEGER NOT NULL,
  shown       INTEGER NOT NULL,       -- 0: new, and its first totals are waiting for an admin
  hidden      INTEGER NOT NULL DEFAULT 0,  -- 1: hidden by an admin
  trusted     INTEGER NOT NULL DEFAULT 0,  -- 1: an admin accepted unlikely totals from it before
  pending     TEXT,                   -- JSON totals waiting for an admin, and why
  why         TEXT,
  reports     INTEGER NOT NULL DEFAULT 0,
  joined      INTEGER NOT NULL,
  updated     INTEGER NOT NULL        -- last heard from; removed after a year of silence
);
