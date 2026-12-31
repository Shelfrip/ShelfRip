"""Phone notification delivery and settings, without sending real notifications."""

import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import discs

TMP = discs.setup_env({})
import app
import paths
import trouble

WEBHOOK = "https://api.brrr.now/v1/br_usr_test-secret"
NTFY = "https://ntfy.sh/test-topic"


class Notifications(unittest.TestCase):
    def send(self, cfg, title="Rip finished", message="Ready for review", error=None):
        """Capture the worker, then run it deterministically with desktop/HTTP mocked."""
        with patch.object(app, "_read_config", return_value=cfg), \
                patch.object(app.RUNTIME, "tray", Mock()), \
                patch.object(app.threading, "Thread") as thread, \
                patch.object(app.urllib.request, "urlopen") as request:
            if error:
                request.side_effect = error
            app.notify(title, message)
            if cfg.get("notifications", True):
                self.assertTrue(thread.call_args.kwargs["daemon"])
                thread.return_value.start.assert_called_once_with()
                thread.call_args.kwargs["target"]()
            else:
                thread.assert_not_called()
            return request

    def test_brrr_preserves_title_and_message_in_json(self):
        title, message = "日本語 — rip finished 📀", 'Ready: "映画"\nReview it now.'
        for webhook in (WEBHOOK, "https://api.brrr.now/v1/br_dev_test-secret"):
            with self.subTest(webhook=webhook):
                request = self.send({"brrr_notify_url": webhook}, title, message)
                request.assert_called_once()
                req = request.call_args.args[0]
                self.assertEqual(req.full_url, webhook)
                self.assertEqual(req.get_method(), "POST")
                self.assertEqual(req.get_header("Content-type"), "application/json")
                self.assertEqual(json.loads(req.data), {"title": title, "message": message})
                self.assertEqual(request.call_args.kwargs, {"timeout": 15})
                request.return_value.close.assert_called_once_with()

    def test_unconfigured_and_disabled_send_nothing(self):
        for cfg in ({}, {"brrr_notify_url": ""},
                    {"notifications": False, "brrr_notify_url": WEBHOOK, "phone_notify_url": NTFY}):
            with self.subTest(cfg=cfg):
                self.send(cfg).assert_not_called()

    def test_ntfy_still_uses_text_body_and_title_header(self):
        request = self.send({"phone_notify_url": NTFY}, "Finished 📀", "映画 ready")
        request.assert_called_once()
        req = request.call_args.args[0]
        self.assertEqual(req.full_url, NTFY)
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.data, "映画 ready".encode("utf-8"))
        self.assertEqual(req.get_header("Title"), "Finished ")
        self.assertEqual(request.call_args.kwargs, {"timeout": 15})

    def test_both_services_receive_the_notification(self):
        request = self.send({"phone_notify_url": NTFY, "brrr_notify_url": WEBHOOK})
        self.assertEqual([c.args[0].full_url for c in request.call_args_list], [NTFY, WEBHOOK])

    def test_brrr_is_attempted_when_ntfy_fails(self):
        request = self.send({"phone_notify_url": NTFY, "brrr_notify_url": WEBHOOK},
                            error=[URLError("offline"), Mock()])
        self.assertEqual([c.args[0].full_url for c in request.call_args_list], [NTFY, WEBHOOK])

    def test_delivery_failures_do_not_escape_worker_or_log_secret(self):
        for error in (TimeoutError(WEBHOOK), URLError(WEBHOOK),
                      HTTPError(WEBHOOK, 401, "Unauthorized", {}, None),
                      HTTPError(WEBHOOK, 429, "Too Many Requests", {}, None)):
            with self.subTest(error=type(error).__name__), \
                    patch("sys.stdout") as stdout, patch("sys.stderr") as stderr:
                self.send({"brrr_notify_url": WEBHOOK}, error=error).assert_called_once()
                # The Failure Is Logged As A Warning, But Never With The Secret Webhook
                written = "".join(str(c.args[0]) for out in (stdout, stderr) for c in out.write.call_args_list)
                self.assertIn("brrr notification failed", written)
                self.assertNotIn(WEBHOOK, written)

    def test_delivery_does_not_block_the_caller(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()

        def blocked_request(*args, **kwargs):
            entered.set()
            release.wait(5)
            finished.set()
            return Mock()

        with patch.object(app, "_read_config", return_value={"brrr_notify_url": WEBHOOK}), \
                patch.object(app.RUNTIME, "tray", Mock()), \
                patch.object(app.urllib.request, "urlopen", side_effect=blocked_request):
            try:
                app.notify("Finished", "Review now")
                self.assertTrue(entered.wait(2))
                self.assertFalse(finished.is_set(), "notify waited for the network request")
            finally:
                release.set()
                self.assertTrue(finished.wait(2))

    def test_invalid_webhook_from_config_is_not_requested(self):
        self.send({"brrr_notify_url": "http://api.brrr.now/v1/secret"}).assert_not_called()


class NotificationSettings(unittest.TestCase):
    def setUp(self):
        paths.write_config({"output_root": str(TMP / "rip"), "plex_library_root": str(TMP / "lib")})
        for target in ("setup_check", "linux_desktop_status"):
            p = patch.object(app, target, return_value=[] if target == "setup_check" else {})
            p.start()
            self.addCleanup(p.stop)

    def row(self):
        return next(r for r in app.settings_view()["settings"] if r["key"] == "brrr_notify_url")

    def test_save_mask_replace_and_remove(self):
        self.assertFalse(self.row()["value"])
        app.save_settings({"brrr_notify_url": " " + WEBHOOK + " "})
        self.assertEqual(app._read_config()["brrr_notify_url"], WEBHOOK)
        self.assertEqual(self.row()["kind"], "secret")
        self.assertIs(self.row()["value"], True)
        self.assertNotIn(WEBHOOK, json.dumps(app.settings_view()))
        app.save_settings({"brrr_notify_url": ""})
        self.assertEqual(app._read_config()["brrr_notify_url"], WEBHOOK)
        replacement = "https://api.brrr.now/v1/br_dev_replacement"
        app.save_settings({"brrr_notify_url": replacement})
        self.assertEqual(app._read_config()["brrr_notify_url"], replacement)
        app.save_settings({"brrr_notify_url": None})
        self.assertEqual(app._read_config()["brrr_notify_url"], "")
        self.assertIs(self.row()["value"], False)

    def test_bad_webhook_is_rejected_without_echoing_or_replacing_secret(self):
        app.save_settings({"brrr_notify_url": WEBHOOK})
        for url in ("http://api.brrr.now/v1/private-key", "https://brrr.now/",
                    "https://api.brrr.now.evil.test/v1/private-key", "https://api.brrr.now/v1/",
                    "https://api.brrr.now/v1/send", WEBHOOK + "?other=private-key",
                    WEBHOOK + "#private-key", WEBHOOK + "\nprivate-key"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError) as raised:
                    app.save_settings({"brrr_notify_url": url})
                self.assertNotIn("private-key", str(raised.exception))
                self.assertNotIn(WEBHOOK, str(raised.exception))
                self.assertEqual(app._read_config()["brrr_notify_url"], WEBHOOK)

    def test_webhook_is_removed_from_diagnostics_and_fixtures(self):
        app.save_settings({"brrr_notify_url": WEBHOOK})
        cfg = app._read_config()
        self.assertNotIn(WEBHOOK, trouble._scrub("Request failed: " + WEBHOOK, cfg))
        self.assertNotIn("brrr_notify_url", discs.fixture_config(cfg))
        with patch.object(app.health, "makemkv_window_open", return_value=False), \
                patch.object(app.health, "leftovers", return_value=[]):
            report = app.make_problem_report()
        with zipfile.ZipFile(report) as z:
            saved = json.loads(z.read("config (keys removed).json"))
            self.assertEqual(saved["brrr_notify_url"], "(removed)")
            self.assertNotIn(WEBHOOK, json.dumps(saved))


if __name__ == "__main__":
    unittest.main()
