from pathlib import Path
import sys
import unittest

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.benchmark_models import _stream_chat_turn


class BenchmarkCompletionTests(unittest.TestCase):
    def test_partial_text_needs_a_done_event(self):
        for done in (True, False):
            events = 'data: {"type":"token","content":"Calendar"}\n\n'
            if done:
                events += 'data: {"type":"done"}\n\n'
            transport = httpx.MockTransport(lambda req: httpx.Response(200, text=events))
            with httpx.Client(transport=transport) as client:
                turn = _stream_chat_turn(client, "https://example.invalid", {}, "fixture", "Calendar?", [], 1)
            self.assertEqual(turn["answer"], "Calendar")
            self.assertEqual(turn["error"] is None, done)
