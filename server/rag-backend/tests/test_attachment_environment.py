import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class ConfigurationTests(unittest.TestCase):
    def test_sync_configures_extractor_before_first_sheet(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / ".env"
            config.write_text("MAX_ATTACHMENT_SHEET_ROWS=2\n")
            env = dict(os.environ, RAG_ENV_FILE=str(config))
            env.pop("MAX_ATTACHMENT_SHEET_ROWS", None)
            for override, expected in ((None, "True"), ("3", "False")):
                if override:
                    env["MAX_ATTACHMENT_SHEET_ROWS"] = override
                result = subprocess.check_output(
                    [sys.executable, "-c", "import sync_wiki, wiki_attachments as w; "
                     "print('Dataset summary:' in w._sheet_markdown([[1], [2], [3]]))"],
                    cwd=Path(__file__).resolve().parents[1], env=env, text=True,
                )
                self.assertEqual(result.strip(), expected)
