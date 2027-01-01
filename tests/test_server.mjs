// test_server.mjs - the disc database (server/worker.js) against an in-memory SQLite stand-in for D1.
// Run: node tests/test_server.mjs   (needs Node 22.5 or later; tests/run_all.py runs it when Node is there)

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

let DatabaseSync;
try { ({ DatabaseSync } = await import("node:sqlite")); }
catch { console.log("skipped: this Node has no node:sqlite (needs 22.5 or later)"); process.exit(0); }

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const worker = (await import(pathToFileURL(path.join(ROOT, "server", "worker.js")).href)).default;
const board = await import(pathToFileURL(path.join(ROOT, "server", "leaderboard.js")).href);

// just enough of D1: prepare().bind().first()/all()/run(), batch(); counts the queries asked
function d1(db) {
  const shim = { queries: 0 };
  const wrap = (sql, args = []) => ({
    bind: (...a) => wrap(sql, a),
    first: async () => { shim.queries++; return db.prepare(sql).get(...args) ?? null; },
    all: async () => { shim.queries++; return { results: db.prepare(sql).all(...args) }; },
    run: async () => { shim.queries++; return db.prepare(sql).run(...args); },
  });
  shim.prepare = sql => wrap(sql);
  shim.batch = async list => Promise.all(list.map(st => st.all()));
  return shim;
}
// the Workers cache, for /v1/export: never a hit here
globalThis.caches ??= { default: { match: async () => undefined, put: async () => {} } };

function freshEnv({ oldSchema = false } = {}) {
  const db = new DatabaseSync(":memory:");
  let schema = fs.readFileSync(path.join(ROOT, "server", "schema.sql"), "utf8");
  if (oldSchema) schema = schema.replace(/\n\s*accepted\s+INTEGER[^\n]*/, "").replace(/\n\s*proposed\s+TEXT[^\n]*/, "");
  db.exec(schema);
  for (const f of fs.readdirSync(path.join(ROOT, "server", "migrations")).sort()) {
    try { db.exec(fs.readFileSync(path.join(ROOT, "server", "migrations", f), "utf8")); }
    catch (e) { assert.match(String(e.message), /duplicate column/); }  // fresh tables already have it
  }
  return { DB: d1(db), SALT: "test", ADMIN_TOKEN: "admin" };
}

let ip = 0;
async function call(env, method, p, body) {
  const req = new Request("http://db.test" + p, {
    method, body: body ? JSON.stringify(body) : undefined,
    headers: { "Content-Type": "application/json", "CF-Connecting-IP": `10.0.0.${++ip}` } });
  const res = await worker.fetch(req, env, { waitUntil() {} });
  return { status: res.status, body: await res.json() };
}

const HASH = "ab".repeat(16);
const install = n => `0000000${n}-aaaa-bbbb-cccc-dddddddddddd`;
const tracks = (comName = "") => ({
  video: { codec: "MPEG2", res: "720x480" },
  audio: [{ lang: "eng", codec: "AC3", ch: 6 }, { lang: "eng", codec: "AC3", ch: 2, commentary: 1, ...(comName ? { name: comName } : {}) }],
  subs: [{ lang: "eng" }, { lang: "fra", forced: 1 }],
});
function filing(n, { accepted = false, extraName = "Making Of", comName = "", tmdb = "603" } = {}) {
  const acc = accepted ? { accepted: true } : {};
  return {
    install_id: install(n), app_version: "1.1.0",
    disc: { content_hash: HASH, signature: "", format: "DVD", label: "MATRIX", name: "The Matrix" },
    media: { kind: "movie", title: "The Matrix", year: "1999", tmdb_id: tmdb, imdb_id: "tt0133093" },
    titles: [
      { source_file: "00001.mpls", duration_s: 8160, size_bytes: 7e9, chapters: 32, role: "main", kept: true,
        tracks: tracks(comName), ...acc },
      { source_file: "00002.mpls", duration_s: 1200, size_bytes: 5e8, chapters: 4, role: "extra", kept: true,
        category: "Featurettes", name: extraName, ...acc },
    ],
  };
}
// ---- the leaderboard
const KEY = n => String(n).padStart(32, "0");
const MONTH = new Date().toISOString().slice(0, 7);
const totals = (discs, each = 90) => ({ xp: discs * each, discs, month: MONTH, month_xp: each, month_discs: 1 });
const join = (env, n, name, t = totals(10)) => call(env, "POST", "/v1/leaderboard", { key: KEY(n), name, ...t });
const update = (env, n, t) => call(env, "POST", "/v1/leaderboard", { key: KEY(n), ...t });
const shown = async (env, period = "all") => (await call(env, "GET", "/v1/leaderboard?period=" + period)).body.entries;
async function asAdmin(env, p, body, token = "admin") {
  const res = await worker.fetch(new Request("http://db.test/v1/admin/" + p, { method: body ? "POST" : "GET",
    headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" }, body: body && JSON.stringify(body) }), env, {});
  return { status: res.status, body: await res.json() };
}

const look = env => call(env, "GET", `/v1/disc?h=${HASH}`);
const main = ans => ans.titles.find(t => t.role === "main");

const tests = {
  async "one person who checked it: 50% sure, not confirmed"() {
    const env = freshEnv();
    assert.equal((await call(env, "POST", "/v1/submit", filing(1))).status, 200);
    const { body } = await look(env);
    assert.equal(body.found, true);
    assert.equal(body.confirmed, false);
    assert.equal(body.confidence, 50);
    assert.equal(main(body).confidence, 50);
    assert.equal(main(body).votes, 1);
  },

  async "clicking through counts half: one check plus one accept isn't confirmed"() {
    const env = freshEnv();
    await call(env, "POST", "/v1/submit", filing(1));
    await call(env, "POST", "/v1/submit", filing(2, { accepted: true }));
    const { body } = await look(env);
    assert.equal(body.agree, 2);
    assert.equal(body.weight, 1.5);
    assert.equal(body.confirmed, false);
    assert.equal(main(body).confirmed, false);
    assert.equal(main(body).weight, 1.5);
    assert.equal(main(body).confidence, 65);
    assert.equal(main(body).accepted, undefined);
  },

  async "two people who checked it confirm it (75%)"() {
    const env = freshEnv();
    await call(env, "POST", "/v1/submit", filing(1));
    await call(env, "POST", "/v1/submit", filing(2));
    const { body } = await look(env);
    assert.equal(body.confirmed, true);
    assert.equal(main(body).confirmed, true);
    assert.equal(main(body).confidence, 75);
  },

  async "a changed title counts fully even when the rest was accepted"() {
    const env = freshEnv();
    await call(env, "POST", "/v1/submit", filing(1, { extraName: "" }));
    const f = filing(2, { accepted: true, extraName: "Making Of" });
    delete f.titles[1].accepted;  // renamed the extra: that title was checked
    await call(env, "POST", "/v1/submit", f);
    await call(env, "POST", "/v1/submit", filing(3, { extraName: "Making Of" }));
    const { body } = await look(env);
    const extra = body.titles.find(t => t.role === "extra");
    assert.equal(extra.name, "Making Of");
    assert.equal(extra.weight, 2);
    assert.equal(extra.confidence, 50);  // 2 for, 1 against
    assert.equal(body.weight, 3);        // not every title was accepted, so the disc vote is full
  },

  async "reports lower confidence"() {
    const env = freshEnv();
    await call(env, "POST", "/v1/submit", filing(1));
    await call(env, "POST", "/v1/submit", filing(2));
    await call(env, "POST", "/v1/report", { install_id: install(3), disc: { content_hash: HASH },
      wrong: { kind: "movie", tmdb_id: "603" }, instead: { kind: "movie", tmdb_id: "604" } });
    const { body } = await look(env);
    assert.equal(body.reported, 1);
    assert.equal(body.confirmed, false);
    assert.equal(body.confidence, 50);
    assert.equal(main(body).confidence, 50);
  },

  async "tracks are kept, cleaned, and commentary names agreed on"() {
    const env = freshEnv();
    await call(env, "POST", "/v1/submit", filing(1, { comName: "Commentary with the Cast" }));
    await call(env, "POST", "/v1/submit", filing(2, { comName: "Commentary with the Cast" }));
    const junk = filing(3);
    junk.titles[0].tracks.audio[0].lang = "english!!";
    await call(env, "POST", "/v1/submit", junk);
    const { body } = await look(env);
    const tr = main(body).tracks;
    assert.deepEqual(tr.video, { codec: "MPEG2", res: "720x480" });
    assert.equal(tr.audio.length, 2);
    assert.equal(tr.audio[1].commentary, 1);
    assert.equal(tr.audio[1].name, "Commentary with the Cast");
    assert.deepEqual(tr.subs, [{ lang: "eng" }, { lang: "fra", forced: 1 }]);
    const recent = await worker.fetch(new Request("http://db.test/v1/admin/recent", {
      headers: { Authorization: "Bearer admin" } }), env, {});
    const rows = (await recent.json()).submissions;
    const odd = rows.find(r => r.titles[0].tracks.audio[0].lang === "");
    assert.ok(odd, "a bad language code is dropped");
  },

  async "1.0.1 filings (no tracks, no accepted) still count fully"() {
    const env = freshEnv();
    for (const n of [1, 2]) {
      const f = filing(n);
      f.app_version = "1.0.1";
      for (const t of f.titles) delete t.tracks;
      await call(env, "POST", "/v1/submit", f);
    }
    const { body } = await look(env);
    assert.equal(body.confirmed, true);
    assert.equal(main(body).votes, 2);
    assert.equal(main(body).tracks, undefined);
  },

  async "a migrated old database works"() {
    const env = freshEnv({ oldSchema: true });
    await call(env, "POST", "/v1/submit", filing(1, { accepted: true }));
    const { body } = await look(env);
    assert.equal(body.weight, 0.5);
    assert.equal(body.confidence, 29);
  },

  async "what Shelfrip suggested is kept, and changed titles are marked"() {
    const env = freshEnv();
    const kept = filing(1);
    kept.proposed = { known: true };
    kept.titles[1].changed = true;               // renamed the extra
    const picked = filing(2);
    picked.disc.content_hash = "cd".repeat(16);
    picked.proposed = { known: true, kind: "movie", title: "The Matrix Reloaded", year: "2003", tmdb_id: "604", season: null };
    const old = filing(3);
    old.disc.content_hash = "ef".repeat(16);
    for (const f of [kept, picked, old]) assert.equal((await call(env, "POST", "/v1/submit", f)).status, 200);
    const recent = await worker.fetch(new Request("http://db.test/v1/admin/recent", {
      headers: { Authorization: "Bearer admin" } }), env, {});
    const rows = (await recent.json()).submissions;
    const by = h => rows.find(r => r.disc_key === "h:" + h);
    assert.deepEqual(by(HASH).proposed, {});
    assert.equal(by(HASH).titles[1].changed, 1);
    assert.equal(by(HASH).titles[0].changed, undefined);
    assert.deepEqual(by("cd".repeat(16)).proposed, { kind: "movie", title: "The Matrix Reloaded", year: "2003", tmdb_id: "604", season: null });
    assert.equal(by("ef".repeat(16)).proposed, null);  // an older app: not known
  },

  async "a locked answer is 100% sure"() {
    const env = freshEnv();
    await worker.fetch(new Request("http://db.test/v1/admin/lock", { method: "POST",
      headers: { Authorization: "Bearer admin", "Content-Type": "application/json" },
      body: JSON.stringify({ disc_key: "h:" + HASH, answer: { kind: "movie", title: "The Matrix", tmdb_id: "603", titles: [] } }) }),
      env, {});
    const { body } = await look(env);
    assert.equal(body.locked, true);
    assert.equal(body.confidence, 100);
  },

  async "shared TMDB key: passes allowed calls on with the server's key"() {
    const env = { ...freshEnv(), TMDB_KEY: "secretkey" };
    const seen = [], realFetch = globalThis.fetch;
    globalThis.fetch = async (u, o) => { seen.push({ u: String(u), o });
      return new Response(JSON.stringify({ results: [{ id: 603 }] }), { status: 200 }); };
    try {
      const r = await call(env, "GET", "/v1/tmdb/search/movie?query=The%20Matrix&include_adult=false");
      assert.equal(r.status, 200);
      assert.equal(r.body.results[0].id, 603);
      assert.equal(seen.length, 1);
      const u = new URL(seen[0].u);
      assert.equal(u.origin + u.pathname, "https://api.themoviedb.org/3/search/movie");
      assert.equal(u.searchParams.get("api_key"), "secretkey");
      assert.equal(u.searchParams.get("query"), "The Matrix");
      for (const p of ["/v1/tmdb/movie/603", "/v1/tmdb/tv/1399/season/2", "/v1/tmdb/tv/1399/external_ids",
                       "/v1/tmdb/movie/603/credits", "/v1/tmdb/tv/1399/aggregate_credits", "/v1/tmdb/tv/1399/images", "/v1/tmdb/configuration"])
        assert.equal((await call(env, "GET", p)).status, 200, p);
      // anything else is refused before TMDB is asked
      const before = seen.length;
      assert.equal((await call(env, "GET", "/v1/tmdb/account")).status, 404);
      assert.equal((await call(env, "GET", "/v1/tmdb/movie/603/account_states")).status, 404);
      assert.equal((await call(env, "GET", "/v1/tmdb/search/movie?query=x&api_key=mine")).status, 400);
      assert.equal(seen.length, before);
      // a v4 token goes in the header, never the address
      env.TMDB_KEY = "eyJabc";
      await call(env, "GET", "/v1/tmdb/movie/603");
      assert.equal(seen.at(-1).o.headers.Authorization, "Bearer eyJabc");
      assert.equal(new URL(seen.at(-1).u).searchParams.get("api_key"), null);
    } finally { globalThis.fetch = realFetch; }
  },

  async "shared TMDB key: missing key, TMDB errors and the daily limit"() {
    const env = freshEnv();
    assert.equal((await call(env, "GET", "/v1/tmdb/movie/603")).status, 503);
    env.TMDB_KEY = "k";
    const realFetch = globalThis.fetch;
    let status = 429;
    globalThis.fetch = async () => new Response("{}", { status, headers: { "Retry-After": "3" } });
    try {
      assert.equal((await call(env, "GET", "/v1/tmdb/movie/603")).status, 429);
      status = 404;
      assert.equal((await call(env, "GET", "/v1/tmdb/movie/999999")).status, 404);
      status = 500;
      assert.equal((await call(env, "GET", "/v1/tmdb/movie/603")).status, 502);
      status = 200;
      const req = () => worker.fetch(new Request("http://db.test/v1/tmdb/movie/603",
        { headers: { "CF-Connecting-IP": "10.9.9.9" } }), env, { waitUntil() {} });
      for (let i = 0; i < 3000; i++) assert.equal((await req()).status, 200);
      const over = await req();
      assert.equal(over.status, 429);
      assert.match((await over.json()).error, /own free key/);
    } finally { globalThis.fetch = realFetch; }
  },

  async "a problem report can carry logs, fetched one report at a time"() {
    const env = freshEnv();
    const logs = Buffer.from("x".repeat(400_000)).toString("base64");  // over the usual 256 KB
    const sent = await call(env, "POST", "/v1/feedback", { install_id: install(1), kind: "problem", title: "t", body: "b", logs });
    assert.equal(sent.status, 200);
    assert.equal((await call(env, "POST", "/v1/feedback", { install_id: install(2), title: "t", logs: "not base64!" })).status, 400);
    assert.equal((await call(env, "POST", "/v1/feedback", { install_id: install(3), title: "t", logs: "A".repeat(1_500_000) })).status, 413);
    const admin = p => worker.fetch(new Request("http://db.test/v1/admin/" + p, { headers: { Authorization: "Bearer admin" } }), env, {});
    const list = await (await admin("feedback")).json();
    assert.equal(list.feedback.length, 1);
    assert.equal(list.feedback[0].logs_size, logs.length);
    assert.equal(list.feedback[0].logs, undefined);  // the list stays small
    const one = await (await admin("feedback/logs?id=" + list.feedback[0].id)).json();
    assert.equal(one.logs, logs);
    assert.equal((await admin("feedback/logs?id=999")).status, 404);
  },

  async "DVD titles a few KB apart are one title: votes meet, nothing listed twice"() {
    // Dec 2026: two people's MakeMKV sizes for the same DVD episodes differ by ~10 KB (6 vs 7
    // chapters); matched by exact size, the votes split and the export listed each episode twice
    const env = freshEnv();
    const dvd = (n, delta, ep2 = 2) => ({
      install_id: install(n), app_version: "1.3.0",
      disc: { content_hash: HASH, signature: "", format: "DVD", label: "SIMPSONS_S8D3", name: "Simpsons" },
      media: { kind: "tv", title: "The Simpsons", year: "1989", tmdb_id: "456", season: 8 },
      titles: [
        { source_file: "", duration_s: 1364, size_bytes: 999131136 + delta, chapters: 6, role: "episode", kept: true, season: 8, episode: 1 },
        { source_file: "", duration_s: 1366, size_bytes: 917002240 + delta, chapters: 6, role: "episode", kept: true, season: 8, episode: ep2 },
        { source_file: "", duration_s: 1366, size_bytes: 917002240 + 300000, chapters: 6, role: "extra", kept: true, category: "Featurettes", name: "Other" },
      ],
    });
    assert.equal((await call(env, "POST", "/v1/submit", dvd(1, 0))).status, 200);
    assert.equal((await call(env, "POST", "/v1/submit", dvd(2, 10240))).status, 200);
    const { body } = await look(env);
    assert.equal(body.titles.length, 3);
    const ep = n => body.titles.filter(t => t.episode === n);
    assert.equal(ep(1).length, 1);
    assert.equal(ep(1)[0].votes, 2);
    assert.equal(ep(1)[0].confirmed, true);
    assert.equal(ep(2)[0].votes, 2);
  },

  async "export: every disc's answer from a few queries, same as looking each one up"() {
    // 2026-12-05: with ~950 discs the export ran 3 queries per disc and failed with a 500
    const env = freshEnv();
    const N = 40;
    for (let i = 0; i < N; i++) {
      const f = filing(1);
      f.disc.content_hash = i.toString(16).padStart(32, "0");
      f.disc.label = "DISC_" + i;
      assert.equal((await call(env, "POST", "/v1/submit", f)).status, 200);
    }
    const two = filing(2); two.disc.content_hash = (5).toString(16).padStart(32, "0"); two.disc.label = "DISC_5";
    assert.equal((await call(env, "POST", "/v1/submit", two)).status, 200);
    env.DB.queries = 0;
    const { status, body } = await call(env, "GET", "/v1/export");
    assert.equal(status, 200);
    assert.ok(env.DB.queries <= 5, `export asked ${env.DB.queries} queries`);
    assert.equal(body.discs.length, N);
    const five = body.discs.find(d => d.disc_key === "h:" + (5).toString(16).padStart(32, "0"));
    const one = await call(env, "GET", "/v1/disc?h=" + (5).toString(16).padStart(32, "0"));
    const { found, disc_key, ...want } = one.body;
    const { disc_key: _k, ...got } = five;
    assert.deepEqual(got, want);
    assert.equal(got.submitters, 2);
  },

  async "leaderboard: joining, updating, renaming and leaving"() {
    const env = freshEnv();
    const a = await join(env, 1, "  Disc   Hoarder ", totals(10));
    assert.deepEqual([a.status, a.body], [200, { ok: true, name: "Disc Hoarder", status: "listed", rank: 1, total: 1, month_rank: 1, month_total: 1 }]);
    assert.equal((await join(env, 2, "Zoë", totals(50))).body.rank, 1);
    assert.deepEqual(await shown(env), [
      { id: 2, place: 1, name: "Zoë", level: 10, rank: "Curator", xp: 4500, discs: 50 },
      { id: 1, place: 2, name: "Disc Hoarder", level: 4, rank: "Collector", xp: 900, discs: 10 }]);
    // the same totals again change nothing, new ones replace the old, and lower ones are believed too
    for (const d of [10, 10, 60, 55]) assert.equal((await update(env, 1, totals(d))).status, 200);
    assert.deepEqual((await shown(env)).map(e => [e.name, e.discs]), [["Disc Hoarder", 55], ["Zoë", 50]]);
    assert.equal((await join(env, 1, "Boxset Betty", totals(55))).body.name, "Boxset Betty");
    assert.equal((await shown(env)).length, 2);
    for (let i = 0; i < 2; i++)
      assert.equal((await call(env, "POST", "/v1/leaderboard/remove", { key: KEY(1) })).status, 200);
    assert.deepEqual((await shown(env)).map(e => e.name), ["Zoë"]);
    assert.equal((await update(env, 1, totals(56))).status, 410);  // an update can't bring it back
    assert.equal((await shown(env)).length, 1);
  },

  async "leaderboard: nothing private is stored or shown"() {
    const env = freshEnv();
    await call(env, "POST", "/v1/submit", filing(1));
    await call(env, "POST", "/v1/leaderboard", { key: KEY(1), name: "Nick", ...totals(3), install_id: install(1), title: "The Matrix" });
    const row = await env.DB.prepare("SELECT * FROM leaderboard").first();
    const kept = JSON.stringify(row);
    for (const secret of [KEY(1), install(1), "Matrix", "10.0."]) assert.ok(!kept.includes(secret), secret);
    const disc = await env.DB.prepare("SELECT install FROM submissions").first();
    assert.ok(!kept.includes(disc.install));
    assert.deepEqual(Object.keys((await shown(env))[0]).sort(), ["discs", "id", "level", "name", "place", "rank", "xp"]);
  },

  async "leaderboard: this month"() {
    const env = freshEnv();
    await join(env, 1, "Old Hand", { ...totals(100), month_xp: 0, month_discs: 0 });
    await join(env, 2, "Newcomer", { ...totals(5), month_xp: 450, month_discs: 5 });
    await join(env, 3, "Wrong Clock", { ...totals(7), month: "2031-01", month_xp: 90, month_discs: 1 });
    assert.deepEqual((await shown(env, "month")).map(e => [e.place, e.name, e.xp, e.discs]), [[1, "Newcomer", 450, 5]]);
    assert.equal((await shown(env)).length, 3);
    await env.DB.prepare("UPDATE leaderboard SET month = '2020-01'").run();  // a month later
    assert.deepEqual(await shown(env, "month"), []);
  },

  async "leaderboard: totals the app can't produce are refused"() {
    const env = freshEnv();
    for (const bad of [{ xp: 49, discs: 1 }, { xp: 5001, discs: 1 }, { xp: 100, discs: 0 }, { xp: -50, discs: -1 }, { xp: 90.5, discs: 1 },
                       { xp: "90", discs: 1 }, { xp: undefined }, { month_discs: 11, month_xp: 990 }, { month_xp: 901 }, { xp: 1e12, discs: 1e10 }])
      assert.equal((await join(env, 1, "Nick", { ...totals(10), ...bad })).status, 400, JSON.stringify(bad));
    assert.equal((await call(env, "POST", "/v1/leaderboard", { key: "short", name: "Nick", ...totals(1) })).status, 400);
    assert.equal((await shown(env)).length, 0);
    assert.equal((await join(env, 1, "Nick", { xp: 0, discs: 0, month: MONTH, month_xp: 0, month_discs: 0 })).status, 200);
    assert.equal((await shown(env)).length, 0);  // joined before filing anything: listed from the first disc
  },

  async "leaderboard: unlikely totals wait for an admin, keeping the last accepted ones"() {
    const env = freshEnv();
    const first = await join(env, 1, "Big Shelf", totals(1501));
    assert.deepEqual([first.body.status, first.body.rank], ["waiting", undefined]);
    assert.equal((await join(env, 2, "All Extras", totals(20, 451))).body.status, "waiting");
    assert.equal((await join(env, 3, "One Box Set", totals(1, 960))).body.status, "listed");
    await join(env, 4, "Jumper", totals(10));
    assert.equal((await update(env, 4, totals(111))).body.status, "held");
    assert.deepEqual((await shown(env)).map(e => [e.name, e.discs]), [["One Box Set", 1], ["Jumper", 10]]);

    assert.equal((await asAdmin(env, "leaderboard", null, "nope")).status, 403);
    const q = (await asAdmin(env, "leaderboard")).body.entries;
    assert.deepEqual(q.map(e => e.name).sort(), ["All Extras", "Big Shelf", "Jumper"]);
    const jumper = q.find(e => e.name === "Jumper");
    assert.deepEqual([jumper.discs, jumper.pending.discs, jumper.why], [10, 111, "101 new discs since the last update"]);
    for (const e of q) assert.equal((await asAdmin(env, "leaderboard", { id: e.id, action: "accept" })).status, 200);
    assert.deepEqual((await shown(env)).map(e => [e.name, e.discs]),
      [["Big Shelf", 1501], ["Jumper", 111], ["All Extras", 20], ["One Box Set", 1]]);
    assert.equal((await asAdmin(env, "leaderboard")).body.entries.length, 0);
    assert.equal((await update(env, 2, totals(21, 451))).body.status, "listed");  // its average was accepted
    assert.equal((await update(env, 2, totals(200, 451))).body.status, "held");   // a jump still isn't
    assert.equal((await update(env, 2, totals(22, 451))).body.status, "listed");  // put right: no longer held
  },

  async "leaderboard: nicknames"() {
    const env = freshEnv();
    await join(env, 1, "Zoë Reel");
    for (const same of ["zoe reel", "ZOE-REEL", "Z.o.e. Reel"]) assert.equal((await join(env, 2, same)).status, 409, same);
    assert.equal((await join(env, 1, "zoe reel")).status, 200);  // your own, written differently
    for (const ok of ["J.R. Smith", "Ann-Marie O'Neil", "光盘收藏家", "Дисковод", "हिन्दी", "4K Dave", "Scunthorpe", "Mr. Grape", "Modern Mike", "Therapist Tim"])
      assert.equal(board.cleanName(ok).error, undefined, ok);
    for (const bad of ["", "x", "a".repeat(25), "see evil.com", "http://x", "me@mail", "<b>hi</b>", "...", "\u202Eabc", "a\u0301\u0301\u0301\u0301b",
                       "Shelfrip Team", "She1frip", "Admin", "Official Bob", "h1tl3r fan", "a nazi", null, {}])
      assert.ok(board.cleanName(bad).error, String(bad));
    assert.equal((await join(env, 3, "Admin")).status, 422);
  },

  async "leaderboard: reports only tell the admin, who can hide, rename or delete"() {
    const env = freshEnv();
    await join(env, 1, "Rude Name");
    const from = (ip, id = 1) => worker.fetch(new Request("http://db.test/v1/leaderboard/report", { method: "POST",
      headers: { "CF-Connecting-IP": ip }, body: JSON.stringify({ id }) }), env, {});
    for (const ip of ["10.1.1.1", "10.1.1.1", "10.1.1.2"]) assert.equal((await from(ip)).status, 200);
    assert.equal((await asAdmin(env, "leaderboard")).body.entries[0].reports, 2);  // one each
    assert.equal((await shown(env)).length, 1);
    for (let i = 0; i < 8; i++) await from("10.1.1.1", 50 + i);
    assert.equal((await from("10.1.1.1", 99)).status, 429);

    await asAdmin(env, "leaderboard", { id: 1, action: "dismiss" });
    assert.equal((await asAdmin(env, "leaderboard")).body.entries.length, 0);
    await asAdmin(env, "leaderboard", { id: 1, action: "rename", name: "Nicer Name" });
    assert.equal((await shown(env))[0].name, "Nicer Name");
    assert.equal((await update(env, 1, totals(11))).body.name, "Nicer Name");  // the app hears about it
    await asAdmin(env, "leaderboard", { id: 1, action: "hide" });
    assert.equal((await shown(env)).length, 0);
    assert.equal((await update(env, 1, totals(12))).body.status, "hidden");
    assert.equal((await asAdmin(env, "leaderboard?all=1")).body.entries.length, 1);
    await asAdmin(env, "leaderboard", { id: 1, action: "show" });
    assert.equal((await shown(env)).length, 1);
    await asAdmin(env, "leaderboard", { id: 1, action: "delete" });
    assert.equal((await update(env, 1, totals(12))).status, 410);
    assert.equal((await asAdmin(env, "leaderboard", { id: 1, action: "hide" })).status, 404);
  },

  async "leaderboard: daily limits, and removal is never limited"() {
    const env = freshEnv();
    await join(env, 1, "Busy");
    for (let i = 0; i < 9; i++) assert.equal((await update(env, 1, totals(10))).status, 200);
    assert.equal((await update(env, 1, totals(10))).status, 429);
    assert.equal((await call(env, "POST", "/v1/leaderboard/remove", { key: KEY(1) })).status, 200);
    await join(env, 2, "Taken");
    const from = (n, name = "New " + n) => worker.fetch(new Request("http://db.test/v1/leaderboard", { method: "POST",
      headers: { "CF-Connecting-IP": "10.2.2.2" }, body: JSON.stringify({ key: KEY(n), name, ...totals(1) }) }), env, {});
    for (let i = 0; i < 12; i++) assert.equal((await from(11, i % 2 ? "Admin" : "Taken")).status, i % 2 ? 422 : 409);  // picking a nickname is free
    for (let n = 10; n < 15; n++) assert.equal((await from(n)).status, 200);
    assert.equal((await from(15)).status, 429);
  },

  async "leaderboard: same levels and ranks as the app"() {
    const py = fs.readFileSync(path.join(ROOT, "progress.py"), "utf8");
    const ranks = [...py.match(/^RANKS = \[([^\]]*)\]/m)[1].matchAll(/\((\d+), "([^"]+)"\)/g)].map(m => [Number(m[1]), m[2]]);
    assert.deepEqual(board.RANKS, ranks);
    for (let n = 1; n < 200; n++) {
      const start = 50 * n * (n - 1);
      assert.equal(board.levelFor(start), n);
      if (n > 1) assert.equal(board.levelFor(start - 1), n - 1);
    }
  },

  async "once a day: old counters and silent entries are cleared"() {
    const env = freshEnv();
    await join(env, 1, "Gone Quiet");
    await join(env, 2, "Still Here");
    await env.DB.prepare("UPDATE leaderboard SET updated = updated - 366 * 86400 WHERE id = 1").run();
    await env.DB.prepare("INSERT INTO limits VALUES ('old', '2026-01-01', 5)").run();
    const today = (await env.DB.prepare("SELECT COUNT(*) n FROM limits").first()).n - 1;
    await worker.scheduled({}, env);
    assert.deepEqual((await shown(env)).map(e => e.name), ["Still Here"]);
    assert.equal((await env.DB.prepare("SELECT COUNT(*) n FROM limits").first()).n, today);
  },

  async "a disc that was only read counts half, and says so"() {
    const env = freshEnv();
    const sent = await call(env, "POST", "/v1/contribute", filing(1));
    assert.equal(sent.status, 200);
    assert.equal(sent.body.kept, undefined);
    let ans = (await look(env)).body;
    assert.equal(ans.tmdb_id, "603");
    assert.deepEqual([main(ans).votes, main(ans).weight, main(ans).scans, main(ans).confirmed], [1, 0.5, 1, false]);
    assert.ok(!("scanned" in main(ans)), "how it was stored stays inside");
    await call(env, "POST", "/v1/contribute", filing(2));
    ans = (await look(env)).body;
    assert.deepEqual([main(ans).weight, main(ans).confirmed], [1, false], "two scans don't confirm");
    await call(env, "POST", "/v1/submit", filing(3));
    ans = (await look(env)).body;
    assert.deepEqual([main(ans).weight, main(ans).scans, main(ans).confirmed], [2, 2, true]);
  },

  async "scanned can't be claimed or dropped by the body"() {
    const env = freshEnv();
    const f = filing(1);
    f.titles.forEach(t => { t.scanned = 1; });
    await call(env, "POST", "/v1/submit", f);
    assert.equal(main((await look(env)).body).weight, 1);
    const g = filing(2);
    g.titles.forEach(t => { t.scanned = 0; });
    await call(env, "POST", "/v1/contribute", g);
    assert.equal(main((await look(env)).body).weight, 1.5);
  },

  async "a scan never replaces your real rip, but a real rip replaces your scan"() {
    const env = freshEnv();
    await call(env, "POST", "/v1/contribute", filing(1, { extraName: "Scanned" }));
    await call(env, "POST", "/v1/submit", filing(1, { extraName: "Ripped" }));
    const again = await call(env, "POST", "/v1/contribute", filing(1, { extraName: "Scanned Again" }));
    assert.equal(again.body.kept, true);
    const ans = (await look(env)).body;
    assert.equal(ans.titles.find(t => t.role === "extra").name, "Ripped");
    assert.deepEqual([main(ans).votes, main(ans).weight, main(ans).scans], [1, 1, undefined]);
  },
};

let failed = 0;
for (const [name, fn] of Object.entries(tests)) {
  try { await fn(); console.log("ok   " + name); }
  catch (e) { failed++; console.log("FAIL " + name + "\n     " + (e.stack || e).split("\n").slice(0, 3).join("\n     ")); }
}
console.log(failed ? `${failed} failed` : "All server tests passed.");
process.exit(failed ? 1 : 0);
