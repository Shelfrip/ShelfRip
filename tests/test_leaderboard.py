"""The opt-in leaderboard: nothing is sent before joining, what's sent, once a day, and leaving (issue #81)."""
import datetime as dt
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parent))
import discs
TMP = discs.setup_env({"install_id": "00000001-aaaa-bbbb-cccc-dddddddddddd"})
import community
import leaderboard
import progress
import web

CFG = {"output_root": str(TMP / "rip"), "community_url": "http://db.test", "install_id": "00000001-aaaa-bbbb-cccc-dddddddddddd"}
DAY = leaderboard.DAY


def file_disc(name, when):
    d = TMP / "rip" / "_Filed" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "plan.json").write_text(json.dumps({"status": "filed", "filed_at": when, "kind": "movie", "title": "Secret Film",
        "format": "DVD", "items": [{"action": "move", "role": "main", "duration_seconds": 60}]}), encoding="utf-8")
    progress.forget_cache()


def refused(code, error=""):
    return urllib.error.HTTPError("http://db.test", code, "", {}, io.BytesIO(json.dumps({"error": error}).encode()))


class Leaderboard(unittest.TestCase):
    def setUp(self):
        leaderboard.STATE_PATH.unlink(missing_ok=True)
        shutil.rmtree(TMP / "rip" / "_Filed", ignore_errors=True)
        file_disc("OLD", "2020-01-05T10:00:00")
        file_disc("NEW", dt.datetime.now().isoformat(timespec="seconds"))
        self.now = 1_800_000_000.0
        self.http = Mock(side_effect=self.server)
        self.reply = {"ok": True, "status": "listed", "rank": 3, "total": 9}
        for p in (patch.object(community, "_http", self.http), patch.object(leaderboard.time, "time", lambda: self.now)):
            p.start()
            self.addCleanup(p.stop)

    def server(self, url, body, **_):
        if isinstance(self.reply, Exception):
            raise self.reply
        return {"name": body.get("name", "Nick"), **self.reply}

    def sent(self):
        return [(c.args[0].removeprefix("http://db.test/v1/leaderboard"), c.args[1]) for c in self.http.call_args_list]

    def saved(self):
        return json.loads(leaderboard.STATE_PATH.read_text(encoding="utf-8"))

    def test_nothing_is_sent_before_joining(self):
        leaderboard.tick(CFG)
        v = leaderboard.view(CFG)
        self.assertFalse(v["joined"])
        self.http.assert_not_called()
        self.assertFalse(leaderboard.STATE_PATH.exists())

    def test_join_sends_only_the_totals(self):
        v = leaderboard.join(" Nick ", CFG)
        (path, body), = self.sent()
        self.assertEqual(path, "")
        key = body.pop("key")
        self.assertRegex(key, r"^[0-9a-f]{32}$")
        self.assertEqual(body, {"name": "Nick", "xp": 120, "discs": 2, "month": dt.date.today().strftime("%Y-%m"),
                                "month_xp": 60, "month_discs": 1})
        self.assertEqual((v["joined"], v["name"], v["rank"], v["total"]), (True, "Nick", 3, 9))
        self.assertNotIn(key, json.dumps(v))  # the page never gets the key
        self.assertEqual(self.saved()["leaving"], [])

    def test_once_a_day_and_only_when_something_changed(self):
        leaderboard.join("Nick", CFG)
        file_disc("THIRD", "2020-02-05T10:00:00")
        self.now += DAY - 60
        leaderboard.tick(CFG)
        self.assertEqual(len(self.sent()), 1)
        self.now += 120
        leaderboard.tick(CFG)
        self.assertEqual(len(self.sent()), 2)
        self.assertNotIn("name", self.sent()[1][1])
        self.assertEqual(self.sent()[1][1]["discs"], 3)
        self.now += 2 * DAY
        leaderboard.tick(CFG)  # the same totals
        self.assertEqual(len(self.sent()), 2)
        self.now += 30 * DAY
        leaderboard.tick(CFG)  # the monthly check-in
        self.assertEqual(len(self.sent()), 3)

    def test_failed_update_is_tried_again_later(self):
        leaderboard.join("Nick", CFG)
        file_disc("THIRD", "2020-02-05T10:00:00")
        self.now += DAY + 1
        self.reply = OSError("offline")
        leaderboard.tick(CFG)
        leaderboard.tick(CFG)
        self.assertEqual(len(self.sent()), 2)  # not every few minutes
        self.now += leaderboard.RETRY + 1
        self.reply = {"ok": True, "status": "listed"}
        leaderboard.tick(CFG)
        self.assertEqual(self.saved()["entry"]["sent"]["discs"], 3)

    def test_a_missing_rip_folder_never_sends_zero(self):
        leaderboard.join("Nick", CFG)
        self.now += DAY + 1
        leaderboard.tick({**CFG, "output_root": str(TMP / "unplugged")})
        shutil.rmtree(TMP / "rip" / "_Filed")  # the folder's there but the drive behind it isn't
        progress.forget_cache()
        leaderboard.tick(CFG)
        self.assertEqual(len(self.sent()), 1)
        with self.assertRaises(leaderboard.Problem):
            leaderboard.join("Nick", {**CFG, "output_root": ""})

    def test_leaving_deletes_and_keeps_trying(self):
        leaderboard.join("Nick", CFG)
        key = self.sent()[0][1]["key"]
        self.reply = OSError("offline")
        v = leaderboard.leave(CFG)
        self.assertEqual((v["joined"], v["leaving"]), (False, True))
        self.assertEqual(self.saved(), {"entry": None, "leaving": [key]})
        self.now += 5 * DAY
        self.reply = {"ok": True}
        leaderboard.tick(CFG)
        self.assertEqual(self.sent()[1:], [("/remove", {"key": key})] * 2)
        self.assertEqual(self.saved(), {"entry": None, "leaving": []})
        leaderboard.tick(CFG)
        self.assertEqual(len(self.sent()), 3)

    def test_an_answer_that_never_came_leaves_no_entry_behind(self):
        self.reply = TimeoutError()
        with self.assertRaises(leaderboard.Problem):
            leaderboard.join("Nick", CFG)
        key = self.sent()[0][1]["key"]
        self.assertEqual(self.saved(), {"entry": None, "leaving": [key]})
        self.reply = {"ok": True}
        leaderboard.tick(CFG)
        self.assertEqual(self.sent()[-1], ("/remove", {"key": key}))

    def test_refused_nickname_says_why(self):
        self.reply = refused(409, "Someone already has that nickname. Pick another.")
        with self.assertRaisesRegex(leaderboard.Problem, "already has"):
            leaderboard.join("Nick", CFG)
        self.assertEqual(self.saved(), {"entry": None, "leaving": []})
        self.reply = refused(404, "not found")
        with self.assertRaisesRegex(leaderboard.Problem, "isn't open yet"):
            leaderboard.join("Nick", CFG)

    def test_removed_by_an_admin_is_not_sent_again(self):
        leaderboard.join("Nick", CFG)
        file_disc("THIRD", "2020-02-05T10:00:00")
        self.now += DAY + 1
        self.reply = refused(410)
        leaderboard.tick(CFG)
        v = leaderboard.view(CFG)
        self.assertEqual((v["joined"], v["status"], v.get("rank")), (True, "gone", None))
        self.now += 60 * DAY
        leaderboard.tick(CFG)
        self.assertEqual(len(self.sent()), 2)

    def test_renamed_by_an_admin(self):
        leaderboard.join("Nick", CFG)
        file_disc("THIRD", "2020-02-05T10:00:00")
        self.now += DAY + 1
        self.reply = {"ok": True, "name": "Nicer", "status": "listed"}
        leaderboard.tick(CFG)
        self.assertEqual(leaderboard.view(CFG)["name"], "Nicer")

    def test_page_calls(self):
        services = SimpleNamespace(read_config=lambda: CFG)
        def post(path, body):
            handler = object.__new__(web.make_handler(services))
            handler.path, handler.headers, handler.send, handler.body = path, {}, Mock(), lambda: body
            handler.do_POST()
            return handler.send.call_args.args[1]
        self.assertEqual(post("/api/leaderboard", {"action": "join", "name": "Nick"})["name"], "Nick")
        self.assertIn("error", post("/api/leaderboard", {"action": "join", "name": " "}))
        self.assertFalse(post("/api/leaderboard", {"action": "leave"})["joined"])
        with patch.object(community, "admin", return_value={"ok": True}) as admin:
            self.assertEqual(post("/api/inboxboard", {"id": "4", "action": "hide"}), {"ok": True})
        self.assertEqual(admin.call_args.args[2], {"id": 4, "action": "hide"})

    @unittest.skipUnless(shutil.which("node"), "Node required for UI regression tests")
    def test_page(self):
        subprocess.run(["node", str(Path(__file__).with_name("leaderboard_ui.cjs"))], check=True)


if __name__ == "__main__":
    unittest.main()
