"""Unit tests for the unified cross-platform benchmark kit (stdlib unittest, zero network required)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

BENCHMARK_DIR = Path(__file__).resolve().parents[1] / "benchmark"
if str(BENCHMARK_DIR) not in sys.path:
    sys.path.insert(0, str(BENCHMARK_DIR))

import compare as bench_compare  # noqa: E402
import run as bench_run  # noqa: E402


class UnifiedBenchmarkKitTests(unittest.TestCase):
    def test_suite_json_is_valid_and_lf_hash_is_crlf_invariant(self) -> None:
        suite, lf_hash = bench_run.load_suite()
        self.assertEqual(len(suite["documents"]), 8)
        self.assertEqual(len(suite["series"]), 6)
        self.assertEqual(sum(len(s["turns"]) for s in suite["series"]), 18)
        self.assertEqual(sum(len(d["sections"]) for d in suite["documents"]), 13)

        with tempfile.TemporaryDirectory() as tmp:
            crlf_copy = Path(tmp) / "suite_crlf.json"
            raw_lf = bench_run.SUITE_PATH.read_bytes().replace(b"\r\n", b"\n")
            crlf_copy.write_bytes(raw_lf.replace(b"\n", b"\r\n"))
            _, crlf_hash = bench_run.load_suite(crlf_copy)
            self.assertEqual(lf_hash, crlf_hash)

    def test_score_checks_require_forbid_and_exact_citations(self) -> None:
        suite, _ = bench_run.load_suite()
        titles = {d["id"]: d["title"] for d in suite["documents"]}
        turn = suite["series"][0]["turns"][0]  # pSYN-412

        good_sources = [
            {
                "title": "Plasmid and Cell Line Inventory.xlsx",
                "url": bench_run.source_url("inventory_xlsx"),
                "section": "Worksheet Plasmids",
            }
        ]
        good = bench_run.score(
            "Plasmid **pSYN-412** confers Puromycin resistance and is stored in -80C Freezer B, Box 12.",
            good_sources,
            turn,
            titles,
        )
        self.assertTrue(good["answer_checks_pass"])
        self.assertTrue(good["source_checks_pass"])
        self.assertEqual(good["expected_source_ranks"], [1])

        bad = bench_run.score(
            "Plasmid pSYN-412 uses Hygromycin in Freezer B, Box 12.",
            [],
            turn,
            titles,
        )
        self.assertFalse(bad["answer_checks_pass"])
        self.assertIn("hygromycin", bad["forbidden_patterns"])
        self.assertFalse(bad["source_checks_pass"])

        # Regression: "Freezer Box:" must not falsely match forbidden "\bfreezer b\b" on pSYN-421 turn
        turn_421 = suite["series"][5]["turns"][2]
        ok_421 = bench_run.score(
            "- Selection Resistance: Hygromycin\n- Freezer Box: -80C Freezer C, Box 21",
            good_sources,
            turn_421,
            titles,
        )
        self.assertTrue(ok_421["answer_checks_pass"])
        self.assertEqual(ok_421["forbidden_patterns"], [])

    def test_compare_pair_and_directory_matrix_output(self) -> None:
        def _fake_report(host: str, ttft: float, total: float, vram_gb: float, ctx: int) -> dict:
            size_bytes = int(5.0 * (1024**3))
            vram_bytes = int(vram_gb * (1024**3))
            return {
                "suite_sha256": "abc123",
                "commit": "deadbeef123456",
                "host": host,
                "model": "qwen2.5:7b",
                "top_k": 6,
                "ollama_version": "0.40.19",
                "models": {"qwen2.5:7b": {"digest": "d1"}, "bge-m3:latest": {"digest": "d2"}},
                "start_state": "model_not_resident",
                "clean_build": {"seconds": 0.4},
                "incremental_build": {"seconds": 0.1},
                "before_chat": [],
                "after_chat": [
                    {
                        "name": "qwen2.5:7b",
                        "context_length": ctx,
                        "size": size_bytes,
                        "size_vram": vram_bytes,
                    }
                ],
                "runtime_telemetry": {
                    "observed_context_lengths": [ctx],
                    "size_gb": 5.0,
                    "size_vram_gb": vram_gb,
                    "gpu_offload_pct": round(100.0 * vram_gb / 5.0, 1),
                },
                "serial": [
                    {
                        "series": "inventory_excel",
                        "turns": [{"ttft_s": ttft * 2, "total_s": total * 2}],
                        "ollama_ps": [],
                    }
                ],
                "serial_summary": {
                    "planned_turns": 18,
                    "completed_turns": 18,
                    "answer_passes": 18,
                    "source_passes": 17,
                    "source_checks": 17,
                    "joint_passes": 18,
                    "median_warm_ttft_s": ttft,
                    "median_warm_total_s": total,
                    "median_warm_chars_per_s": 85.0,
                },
                "parallel": [],
                "parallel_wall_s": total * 4,
                "parallel_summary": {
                    "planned_turns": 6,
                    "completed_turns": 6,
                    "joint_passes": 6,
                },
            }

        mac = _fake_report("MacStudio", 0.5, 1.5, 5.0, 16384)
        a8 = _fake_report("GeekomA8", 1.0, 3.0, 5.0, 16384)
        md = bench_compare.compare_pair(mac, a8, strict=True)
        self.assertIn("MacStudio", md)
        self.assertIn("GeekomA8", md)
        self.assertIn("2.00×", md)
        self.assertIn("100%", md)

        with tempfile.TemporaryDirectory() as tmp:
            d_mac = Path(tmp) / "mac"
            d_a8 = Path(tmp) / "a8"
            d_mac.mkdir()
            d_a8.mkdir()
            (d_mac / "matrix-summary.json").write_text(json.dumps({"reports": [mac]}), encoding="utf-8")
            (d_a8 / "matrix-summary.json").write_text(json.dumps({"reports": [a8]}), encoding="utf-8")
            self.assertEqual(bench_compare.main([str(d_mac), str(d_a8), "--strict"]), 0)


if __name__ == "__main__":
    unittest.main()
