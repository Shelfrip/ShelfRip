"""Real HTTP requests against both handlers, without ripping or external services."""
import http.client
import os
import shutil
import subprocess
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import discs

TMP = discs.setup_env({})
import app
import review


class ProxyAccess(unittest.TestCase):
    def request(self, handler, host, origin=None, method="GET", extra=()):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
        thread.start()
        try:
            with patch.object(review, "PORT", server.server_port), patch.object(review, "plan_new_folders", return_value=[]):
                conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                try:
                    # Exercise the shared scan route with disc scanning stubbed out.
                    conn.putrequest(method, "/" if method == "GET" else "/api/scan", skip_host=True)
                    if host is not None:
                        conn.putheader("Host", host.format(port=server.server_port))
                    if origin is not None:
                        conn.putheader("Origin", origin.format(port=server.server_port))
                    for name, value in extra:
                        conn.putheader(name, value)
                    if method == "POST":
                        # /api/scan accepts an empty body. A forbidden origin is rejected
                        # before reading one: sending a body afterwards can reset the
                        # socket on Windows before the client receives the 403 response.
                        conn.putheader("Content-Length", "0")
                    conn.endheaders()
                    response = conn.getresponse()
                    response.read()
                    return response.status
                finally:
                    conn.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_access_policy(self):
        external = "https://shelfrip.example.org"
        for handler in (app.Handler, review.Handler):
            for configured in ("", external):
                with self.subTest(handler=handler.__module__, configured=configured), patch.object(review, "EXTERNAL_ORIGIN", configured):
                    self.assertEqual(self.request(handler, "localhost:{port}"), 200)
                    self.assertEqual(self.request(handler, "127.0.0.1:{port}"), 200)
                    self.assertEqual(self.request(handler, "shelfrip.example.org"), 200 if configured else 403)
                    for host in (None, "evil.example", "shelfrip.example.org.evil", "shelfrip.example.org:444"):
                        self.assertEqual(self.request(handler, host), 403)
                    for origin in (None, "http://localhost:{port}", "http://127.0.0.1:{port}"):
                        self.assertEqual(self.request(handler, "localhost:{port}", origin, "POST"), 200)
                    self.assertEqual(self.request(handler, "localhost:{port}", external, "POST"), 200 if configured else 403)
                    for origin in ("null", "http://shelfrip.example.org", external + ".evil", external + ":444"):
                        self.assertEqual(self.request(handler, "localhost:{port}", origin, "POST"), 403)
                    self.assertEqual(self.request(handler, "evil.example", extra=(("X-Forwarded-Host", "localhost:{port}"),)), 403)
                    self.assertEqual(self.request(handler, "localhost:{port}", "https://evil.example", "POST",
                        (("X-Forwarded-Origin", external),)), 403)
                    self.assertEqual(self.request(handler, "localhost:{port}", extra=(("Host", "evil.example"),)), 403)

    def test_nondefault_port(self):
        with patch.object(review, "EXTERNAL_ORIGIN", "https://shelfrip.example.org:8443"):
            self.assertEqual(self.request(app.Handler, "shelfrip.example.org:8443", "https://shelfrip.example.org:8443", "POST"), 200)
            self.assertEqual(self.request(app.Handler, "shelfrip.example.org"), 403)

    def test_configuration(self):
        self.assertEqual(review.external_origin(""), "")
        self.assertEqual(review.external_origin("https://ShelfRip.example.org:443"), "https://shelfrip.example.org")
        self.assertEqual(review.external_origin("http://localhost:8080"), "http://localhost:8080")
        self.assertEqual(review.external_origin("https://[::1]:8443"), "https://[::1]:8443")
        for value in ("*", "null", "example.org", "ftp://example.org", "https://*.example.org",
                      "https://user:password@example.org", "https://example.org/", "https://example.org/path",
                      "https://example.org?query", "https://example.org#fragment", "https://example.org:0",
                      "https://example.org:65536", "https://example.org:abc", "https://example.org\n",
                      " https://example.org", "https://example.org,https://other.example.org"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "SHELFRIP_EXTERNAL_ORIGIN"):
                review.external_origin(value)

    def test_environment_at_startup(self):
        for origin in ("", "https://shelfrip.example.org", "https://*.example.org"):
            with self.subTest(origin=origin):
                result = subprocess.run([sys.executable, "-c", "import review; print(review.EXTERNAL_ORIGIN)"],
                    cwd=Path(__file__).resolve().parent.parent,
                    env={**os.environ, "SHELFRIP_EXTERNAL_ORIGIN": origin},
                    capture_output=True, text=True, timeout=15)
                if "*" in origin:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("SHELFRIP_EXTERNAL_ORIGIN", result.stderr)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), origin)


if __name__ == "__main__":
    try:
        unittest.main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
