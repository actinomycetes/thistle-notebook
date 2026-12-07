"""Check crawler reauthentication state without a live wiki or saved credentials."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import rag_server
import sync_wiki
from wiki_sync_status import crawler_login_marker


class CrawlerLoginTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tempdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.marker = tempdir / "private" / "session.json.login-required"
        self.enterContext(patch.object(sync_wiki, "CRAWLER_LOGIN_MARKER", self.marker))
        self.enterContext(patch.object(rag_server, "CRAWLER_LOGIN_MARKER", self.marker))
        self.notify = self.enterContext(patch.object(sync_wiki, "notify_windows"))

    def test_session_probe_distinguishes_authentication_from_outages(self):
        for status, payload, error in (
            (200, {"type": "known"}, None),
            (200, {"type": "anonymous"}, sync_wiki.CrawlerLoginRequired),
            (302, {}, sync_wiki.CrawlerLoginRequired),
            (401, {}, sync_wiki.CrawlerLoginRequired),
            (503, {}, RuntimeError),
        ):
            with self.subTest(status=status, payload=payload):
                api = Mock()
                response = api.get.return_value
                response.status, response.ok, response.json.return_value = status, status == 200, payload
                if error:
                    with self.assertRaises(error) as caught:
                        sync_wiki.verify_crawler_session(api, "https://fixture.invalid")
                    self.assertIs(type(caught.exception), error)
                else:
                    sync_wiki.verify_crawler_session(api, "https://fixture.invalid")
                api.get.assert_called_once_with("https://fixture.invalid/rest/api/user/current", max_redirects=0, max_retries=2)
                response.dispose.assert_called_once()

    def test_marker_follows_the_configured_session_path(self):
        configured = self.marker.with_name("session.json")
        with patch.dict("os.environ", AUTH_STATE_FILE=str(configured)):
            self.assertEqual(crawler_login_marker(Path("/unused")), self.marker)
        with patch.dict("os.environ", AUTH_STATE_FILE=""):
            self.assertEqual(crawler_login_marker(Path("/base")), Path("/base/auth_state.json.login-required"))
        with patch.dict("os.environ", AUTH_STATE_FILE="auth_state.json"):
            self.assertEqual(crawler_login_marker(Path("/base")), Path("/base/auth_state.json.login-required"))

    async def test_nightly_auth_failure_and_success_surface_in_health(self):
        with patch("sys.argv", ["sync_wiki.py"]), patch.object(sync_wiki, "sync_space") as sync:
            sync.side_effect = RuntimeError("Wiki unavailable.")
            with self.assertRaises(RuntimeError):
                sync_wiki.main()
            self.assertFalse((await rag_server.health())["wiki_sync_login_required"])

            sync.side_effect = sync_wiki.CrawlerLoginRequired("Synthetic session expired.")
            with self.assertRaises(SystemExit) as failed:
                sync_wiki.main()
            self.assertEqual(failed.exception.code, 1)
            self.assertTrue((await rag_server.health())["wiki_sync_login_required"])
            self.assertEqual(self.marker.read_text(), "")
            self.notify.assert_called_once()

            sync.side_effect = None
            sync_wiki.main()
            self.assertFalse((await rag_server.health())["wiki_sync_login_required"])

    def test_interactive_verified_sign_in_clears_the_marker(self):
        self.marker.parent.mkdir()
        self.marker.touch()
        with patch("sys.argv", ["sync_wiki.py", "--login"]), patch.object(sync_wiki, "interactive_login") as login:
            login.side_effect = sync_wiki.CrawlerLoginRequired("Synthetic login incomplete.")
            with self.assertRaises(SystemExit):
                sync_wiki.main()
            self.assertTrue(self.marker.is_file())
            login.side_effect = None
            sync_wiki.main()
            self.assertFalse(self.marker.is_file())
