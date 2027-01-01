// The opt-in public leaderboard (shelfrip.com/leaderboard). worker.js passes in its helpers.
//
// Separate from the disc database on purpose: an entry belongs to a random key the app makes when
// someone joins, never to the install id used for sharing discs, so a nickname can't be looked up
// against the discs its owner shared. Only a salted hash of the key is kept.
//
// The app sends its current totals and each update replaces the last, so repeats can't add up.
// Scores are the app's own count and can't be proven: impossible ones are refused, unlikely ones
// wait for an admin while the page keeps showing the last accepted numbers.

const XP_PER_DISC_MIN = 50;      // progress.py gives 50 for filing any disc
const XP_PER_DISC_MAX = 5000;    // 300 named extras on one 4K disc, with a day's goal bonuses, is under this
const USUAL_XP_PER_DISC = 450;   // 99% of shared discs are worth 440 or less (Dec 2026)
const USUAL_XP_FEW_DISCS = 1200; // with under FEW_DISCS, one big disc can pull the average up
const FEW_DISCS = 20;
const MAX_NEW_DISCS = 100;       // filed since the last accepted update
const MAX_FIRST_DISCS = 1500;
const MAX_TOTAL = 1e9;
const PER_ENTRY_PER_DAY = 10, NEW_PER_IP_PER_DAY = 5, REPORTS_PER_IP_PER_DAY = 10, CALLS_PER_IP_PER_DAY = 200;
const PAGE_SIZE = 500;
const CACHE_SECONDS = 1800;      // at Cloudflare, then again in the browser: an hour at most
const KEEP_DAYS = 365;           // the app checks in monthly, so a year of silence means it's gone

// Same as progress.py (tests/test_server.mjs compares them): level n starts at 50*n*(n-1) XP.
export const RANKS = [[1, "Rookie"], [3, "Collector"], [6, "Archivist"], [10, "Curator"], [15, "Librarian"],
  [21, "Vault Keeper"], [30, "Legend"]];
export function levelFor(xp) {
  let n = Math.max(1, Math.floor((1 + Math.sqrt(1 + xp / 12.5)) / 2));
  while (50 * (n + 1) * n <= xp) n++;
  while (n > 1 && 50 * n * (n - 1) > xp) n--;
  return n;
}
const rankName = level => RANKS.filter(([from]) => level >= from).at(-1)[1];

// ------------------------------------------------------------------ nicknames

// Words no nickname may contain, and ones it may not be or have as a whole word (they turn up inside
// ordinary names). ROT13, so this file can be read and searched without them.
const rot13 = s => s.replace(/[a-z]/g, c => String.fromCharCode((c.charCodeAt(0) - 84) % 26 + 97));
const NEVER = rot13("avttre avttn snttbg shpx uvgyre crqbcuvyr").split(" ");
const NOT_AS_A_WORD = rot13("snt phag xvxr fcvp puvax genaal ergneq pbba encr encvfg anmv fuvg cbea crqb").split(" ");
const STAFF = new Set(["admin", "administrator", "moderator", "mod", "official", "support", "staff", "owner", "developer"]);
const unleet = s => s.replace(/[013457]/g, c => ({ 0: "o", 1: "i", 3: "e", 4: "a", 5: "s", 7: "t" })[c]);

// How two nicknames are compared: case, accents, spaces and punctuation don't make a new one.
export const nameKey = name => name.normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[^\p{L}\p{N}\p{M}]/gu, "");

// The nickname tidied up, or { error } with what to tell the person.
export function cleanName(raw) {
  const name = String(raw ?? "").slice(0, 200).normalize("NFKC").replace(/\s+/g, " ").trim();
  const length = [...name].length;
  if (length < 2 || length > 24) return { error: "Pick a nickname from 2 to 24 characters long." };
  if (/[/@:\\]|\p{L}\.\p{L}{2,}|^www\b/u.test(name)) return { error: "A nickname can't contain a link or an address." };
  if (!/^[\p{L}\p{N}\p{M} _\-'.!&]+$/u.test(name) || /\p{M}{3}/u.test(name) || !/[\p{L}\p{N}]/u.test(name))
    return { error: "Use letters, numbers, spaces and simple punctuation in your nickname." };
  const key = nameKey(name), words = name.split(/[^\p{L}\p{N}\p{M}]+/u).map(nameKey).filter(Boolean);
  if (key.length < 2) return { error: "Use at least two letters or numbers in your nickname." };
  const plain = unleet(key);
  if (NEVER.some(w => plain.includes(w)) || [plain, ...words.map(unleet)].some(w => NOT_AS_A_WORD.includes(w.replace(/s$/, "")) || NOT_AS_A_WORD.includes(w)))
    return { error: "That nickname isn't allowed. Pick another." };
  if (key.replace(/[1i]/g, "l").replace(/3/g, "e").includes("shelfrlp") || STAFF.has(key) || words.some(w => STAFF.has(w)))
    return { error: "That nickname could be mistaken for the people who run Shelfrip. Pick another." };
  return { name, key };
}

// ------------------------------------------------------------------ totals

const whole = v => Number.isSafeInteger(v) && v >= 0 && v <= MAX_TOTAL;
const possible = (xp, discs) => xp >= XP_PER_DISC_MIN * discs && xp <= XP_PER_DISC_MAX * discs;

// The month it is for anyone on Earth right now (people's clocks run up to 14 hours ahead, 12 behind).
const monthAt = ms => new Date(ms).toISOString().slice(0, 7);
const monthsNow = () => [monthAt(Date.now()), monthAt(Date.now() + 14 * 36e5), monthAt(Date.now() - 12 * 36e5)];

// {xp, discs, month, month_xp, month_discs}, or null when the app can't have counted that.
function cleanTotals(b) {
  const t = { xp: b.xp, discs: b.discs, month: "", month_xp: 0, month_discs: 0 };
  if (!whole(t.xp) || !whole(t.discs) || !possible(t.xp, t.discs)) return null;
  if (monthsNow().includes(b.month)) {  // a PC with its clock wrong still gets its all-time place
    if (!whole(b.month_xp) || !whole(b.month_discs) || !possible(b.month_xp, b.month_discs)
        || b.month_xp > t.xp || b.month_discs > t.discs) return null;
    Object.assign(t, { month: b.month, month_xp: b.month_xp, month_discs: b.month_discs });
  }
  return t;
}

// Why these totals should wait for an admin, or "" when they look like anyone's.
// `old` is the entry as it stands (null for a new one); `old.trusted`: an admin has accepted it before.
function unlikely(t, old) {
  const each = t.discs ? t.xp / t.discs : 0, first = !old || !old.shown;
  if (!old?.trusted) {
    if (each > (t.discs < FEW_DISCS ? USUAL_XP_FEW_DISCS : USUAL_XP_PER_DISC)) return `${Math.round(each)} XP per disc`;
    if (first && t.discs > MAX_FIRST_DISCS) return `joined with ${t.discs} discs`;
  }
  if (!first && t.discs - old.discs > MAX_NEW_DISCS) return `${t.discs - old.discs} new discs since the last update`;
  if (!first && t.xp - old.xp > MAX_NEW_DISCS * USUAL_XP_PER_DISC) return `${t.xp - old.xp} new XP since the last update`;
  return "";
}

const TAKEN = "Someone already has that nickname. Pick another.";
const taken = e => /UNIQUE constraint failed: leaderboard\.name_key/.test(String(e && e.message));
const statusOf = row => row.hidden ? "hidden" : row.shown ? (row.pending ? "held" : "listed") : "waiting";

// ------------------------------------------------------------------ the calls

export function leaderboard({ json, Refusal, bump, sha, body }) {
  const now = () => Math.floor(Date.now() / 1000);
  const ipOf = req => req.headers.get("CF-Connecting-IP") || "";

  async function keyOf(b, env) {
    const key = String(b.key ?? "");
    if (!/^[0-9a-f]{32}$/.test(key)) throw new Refusal("bad key");
    return sha(env.SALT + "|leaderboard|" + key);
  }
  const find = (env, key) => env.DB.prepare("SELECT * FROM leaderboard WHERE key = ?").bind(key).first();
  const pageUrl = (req, period) => new URL("/v1/leaderboard?period=" + period, req.url).toString();
  const forget = async req => {  // so joining, renaming and leaving show at once where you are
    for (const p of ["all", "month"]) await caches.default.delete?.(new Request(pageUrl(req, p)));
  };

  async function places(env, row) {
    if (row.hidden || !row.shown || !row.discs) return {};
    const month = monthAt(Date.now()), mine = row.month === month && row.month_discs > 0;
    const r = await env.DB.prepare(
      `SELECT COUNT(*) total, SUM(xp > ?1 OR (xp = ?1 AND id < ?2)) ahead, SUM(month = ?3 AND month_discs > 0) month_total,
         SUM(month = ?3 AND month_discs > 0 AND (month_xp > ?4 OR (month_xp = ?4 AND id < ?2))) month_ahead
       FROM leaderboard WHERE shown = 1 AND hidden = 0 AND discs > 0`).bind(row.xp, row.id, month, row.month_xp).first();
    return { rank: r.ahead + 1, total: r.total, ...(mine ? { month_rank: r.month_ahead + 1, month_total: r.month_total } : {}) };
  }

  // {key, name?, xp, discs, month, month_xp, month_discs}. With a name: join, or change the nickname.
  // Without one: update an entry, 410 if it's gone (so an update can't bring back a removed entry).
  async function save(req, env) {
    const b = await body(req), key = await keyOf(b, env), t = cleanTotals(b);
    if (!t) throw new Refusal("those totals don't add up");
    await bump(env, await sha(env.SALT + "|lbip|" + ipOf(req)), CALLS_PER_IP_PER_DAY, "too many leaderboard updates today, try again tomorrow");
    let named = null;
    if (b.name !== undefined) {
      named = cleanName(b.name);
      if (named.error) throw new Refusal(named.error, 422);
      const other = await env.DB.prepare("SELECT key FROM leaderboard WHERE name_key = ?").bind(named.key).first();
      if (other && other.key !== key) throw new Refusal(TAKEN, 409);
    }
    // after the nickname is known to be fine, so trying a few doesn't use up the day's changes
    await bump(env, await sha(env.SALT + "|lbkey|" + key), PER_ENTRY_PER_DAY, "too many leaderboard updates today, try again tomorrow");
    const old = await find(env, key);
    if (!old && !named) throw new Refusal("this entry isn't on the leaderboard any more", 410);
    const why = unlikely(t, old);
    try {
      if (!old) {
        await bump(env, await sha(env.SALT + "|lbnew|" + ipOf(req)), NEW_PER_IP_PER_DAY, "too many new entries from here today, try again tomorrow");
        await env.DB.prepare(
          `INSERT INTO leaderboard (key, name, name_key, xp, discs, month, month_xp, month_discs, shown, pending, why, joined, updated)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)`
        ).bind(key, named.name, named.key, ...(why ? [0, 0, "", 0, 0, 0, JSON.stringify(t), why]
          : [t.xp, t.discs, t.month, t.month_xp, t.month_discs, 1, null, null]), now(), now()).run();
      } else {
        if (named) await env.DB.prepare("UPDATE leaderboard SET name = ?, name_key = ? WHERE id = ?").bind(named.name, named.key, old.id).run();
        if (why) await env.DB.prepare("UPDATE leaderboard SET pending = ?, why = ?, updated = ? WHERE id = ?")
          .bind(JSON.stringify(t), why, now(), old.id).run();
        else await accept(env, old.id, t);
      }
    } catch (e) {
      if (taken(e)) throw new Refusal(TAKEN, 409);
      throw e;
    }
    if (named) await forget(req);
    const row = await find(env, key);
    return json({ ok: true, name: row.name, status: statusOf(row), ...await places(env, row) });
  }

  const accept = (env, id, t) => env.DB.prepare(
    `UPDATE leaderboard SET xp = ?, discs = ?, month = ?, month_xp = ?, month_discs = ?, shown = 1, pending = NULL, why = NULL,
       updated = ? WHERE id = ?`).bind(t.xp, t.discs, t.month, t.month_xp, t.month_discs, now(), id).run();

  async function remove(req, env) {  // ok whether or not it was there: the app asks until it hears yes
    const key = await keyOf(await body(req), env);
    await env.DB.prepare("DELETE FROM leaderboard WHERE key = ?").bind(key).run();
    await forget(req);
    return json({ ok: true });
  }

  async function report(req, env) {  // from the page: only ever tells an admin, never hides anything
    const b = await body(req), id = Number(b.id), ip = ipOf(req);
    if (!Number.isSafeInteger(id)) throw new Refusal("bad id");
    await bump(env, await sha(env.SALT + "|lbreport|" + ip), REPORTS_PER_IP_PER_DAY, "too many reports today, try again tomorrow");
    try { await bump(env, await sha(`${env.SALT}|lbreport|${ip}|${id}`), 1); }
    catch (e) { if (e instanceof Refusal) return json({ ok: true }); throw e; }  // the same one again today: counted once
    await env.DB.prepare("UPDATE leaderboard SET reports = reports + 1 WHERE id = ? AND shown = 1 AND hidden = 0").bind(id).run();
    return json({ ok: true });
  }

  async function page(req, url, env, ctx) {
    const period = url.searchParams.get("period") === "month" ? "month" : "all";
    const cache = caches.default, ck = new Request(pageUrl(req, period)), hit = await cache.match(ck);
    if (hit) return hit;
    const month = monthAt(Date.now()), shown = "shown = 1 AND hidden = 0";
    const { results } = period === "month"
      ? await env.DB.prepare(`SELECT id, name, xp, month_xp, month_discs FROM leaderboard WHERE ${shown} AND month = ? AND month_discs > 0
          ORDER BY month_xp DESC, id LIMIT ${PAGE_SIZE}`).bind(month).all()
      : await env.DB.prepare(`SELECT id, name, xp, discs FROM leaderboard WHERE ${shown} AND discs > 0
          ORDER BY xp DESC, id LIMIT ${PAGE_SIZE}`).all();
    const entries = results.map((r, i) => {
      const level = levelFor(r.xp);  // always the all-time level, on the month's board too
      return { id: r.id, place: i + 1, name: r.name, level, rank: rankName(level),
        xp: period === "month" ? r.month_xp : r.xp, discs: period === "month" ? r.month_discs : r.discs };
    });
    const res = json({ period, month, updated_at: new Date().toISOString(), entries }, 200,
      { "Cache-Control": `public, max-age=${CACHE_SECONDS}` });
    ctx.waitUntil(cache.put(ck, res.clone()));
    return res;
  }

  // ---------------------------------------------------------------- admin (worker.js checks the token)

  async function admin(req, url, env) {
    if (req.method === "GET") {  // entries waiting for a look; ?all=1: every entry
      const all = url.searchParams.get("all") === "1";
      const { results } = await env.DB.prepare(
        `SELECT id, name, xp, discs, month, month_xp, month_discs, shown, hidden, trusted, pending, why, reports, joined, updated
           FROM leaderboard ${all ? "" : "WHERE hidden = 0 AND (pending IS NOT NULL OR reports > 0)"}
           ORDER BY updated DESC LIMIT 500`).all();
      return json({ entries: results.map(r => ({ ...r, status: statusOf(r), pending: r.pending ? JSON.parse(r.pending) : null })) });
    }
    const b = await body(req);
    const row = await env.DB.prepare("SELECT * FROM leaderboard WHERE id = ?").bind(Number(b.id) || 0).first();
    if (!row) throw new Refusal("no such entry", 404);
    const set = (sql, ...args) => env.DB.prepare(`UPDATE leaderboard SET ${sql} WHERE id = ?`).bind(...args, row.id).run();
    if (b.action === "accept") {  // the held numbers are fine; this entry's average isn't questioned again
      if (row.pending) await accept(env, row.id, JSON.parse(row.pending));
      await set("trusted = 1");
    } else if (b.action === "dismiss") await set("reports = 0");
    else if (b.action === "hide") await set("hidden = 1, reports = 0");
    else if (b.action === "show") await set("hidden = 0");
    else if (b.action === "delete") await env.DB.prepare("DELETE FROM leaderboard WHERE id = ?").bind(row.id).run();
    else if (b.action === "rename") {
      const named = cleanName(b.name);
      if (named.error) throw new Refusal(named.error, 422);
      try { await set("name = ?, name_key = ?, reports = 0", named.name, named.key); }
      catch (e) { if (taken(e)) throw new Refusal(TAKEN, 409); throw e; }
    } else throw new Refusal("unknown action");
    await forget(req);
    return json({ ok: true });
  }

  const tidy = env => env.DB.prepare("DELETE FROM leaderboard WHERE updated < ?").bind(now() - KEEP_DAYS * 86400).run();

  return { save, remove, report, page, admin, tidy };
}
