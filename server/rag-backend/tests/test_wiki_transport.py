"""Exercise the crawler against a loopback HTTP server that drops connections."""
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import traceback
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

import sync_wiki


@unittest.skipUnless(sync_playwright, "requires Playwright")
class WikiTransportTests(unittest.TestCase):
    def test_reset_recovery_and_safe_failure(self):
        attempts = Counter()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                attempts[self.path] += 1
                if self.path == "/always-reset" or (self.path == "/page?start=500" and attempts[self.path] == 1):
                    self.close_connection = True
                    return
                self.send_response(401 if self.path == "/unauthorized" else 200)
                self.end_headers()

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                with sync_playwright() as pw:
                    api = pw.request.new_context(base_url=f"http://127.0.0.1:{server.server_port}",
                                                 extra_http_headers={"Cookie": "synthetic-session-marker"})
                    for path, status in (("/page?start=500", 200), ("/healthy", 200), ("/unauthorized", 401)):
                        response = sync_wiki._wiki_get(api, path)
                        self.assertEqual(response.status, status)
                        response.dispose()
                    try:
                        sync_wiki._wiki_get(api, "/always-reset")
                    except OSError:
                        self.assertNotIn("synthetic-session-marker", traceback.format_exc())
                    else:
                        self.fail("Persistent resets must abort the crawl")
                    api.dispose()
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(attempts, {"/page?start=500": 2, "/healthy": 1, "/unauthorized": 1, "/always-reset": 3})
