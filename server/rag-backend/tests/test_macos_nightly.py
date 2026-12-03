from pathlib import Path
import sys
import tempfile
from unittest import SkipTest, TestCase
from unittest.mock import patch


if sys.platform != "darwin":
    raise SkipTest("These tests exercise the macOS launchd runner.")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import macos_nightly as jobs


class MacNightlyTests(TestCase):
    def test_running_index_defers_every_operation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(jobs, "health", return_value={"reindexing": True, "indexed_chunks": 1}), \
                    patch.object(jobs, "command") as command:
                jobs.nightly(root, {})
            command.assert_not_called()

    def test_failed_deployment_restores_previous_release(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            previous, candidate = root / "previous", root / "candidate"
            previous.mkdir()
            candidate.mkdir()
            (previous / ".revision").write_text("previous\n")
            (root / "current").symlink_to(previous)
            with patch.object(jobs, "health", return_value={"reindexing": False, "indexed_chunks": 10}), \
                    patch.object(jobs, "command"), \
                    patch.object(jobs, "git", return_value="candidate"), \
                    patch.object(jobs, "prepare_release", return_value=candidate), \
                    patch.object(jobs, "restart") as restart, \
                    patch.object(jobs, "wait_for_health", side_effect=[RuntimeError("failed"), None]):
                with self.assertRaisesRegex(RuntimeError, "failed"):
                    jobs.nightly(root, {"repo": folder, "branch": "main"})
            self.assertEqual((root / "current").resolve(), previous.resolve())
            self.assertEqual(restart.call_count, 2)
