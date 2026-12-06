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

    def test_matrix_summary_validation_strict_flags_and_empty_turns_safety(self) -> None:
        base = {
            "suite_sha256": "abc123",
            "commit": "deadbeef123456",
            "git_dirty": False,
            "host": "HostA",
            "model": "qwen2.5:7b",
            "top_k": 6,
            "ollama_think": False,
            "ollama_num_ctx": 16384,
            "ollama_version": "0.40.19",
            "models": {"qwen2.5:7b": {"digest": "d1"}, "bge-m3:latest": {"digest": "d2"}},
            "start_state": "model_not_resident",
            "clean_build": {"seconds": 0.4},
            "incremental_build": {"seconds": 0.1},
            "before_chat": [],
            "after_chat": [],
            "runtime_telemetry": {"observed_context_lengths": [16384], "size_gb": 5.0, "size_vram_gb": 5.0, "gpu_offload_pct": 100.0},
            "serial": [{"series": "inventory_excel", "turns": [], "ollama_ps": []}],
            "serial_summary": {
                "planned_turns": 18,
                "completed_turns": 18,
                "answer_passes": 18,
                "source_passes": 17,
                "source_checks": 17,
                "planned_source_checks": 17,
                "joint_passes": 18,
                "median_warm_ttft_s": 0.5,
                "median_warm_total_s": 1.5,
                "median_warm_chars_per_s": 85.0,
            },
        }
        other = json.loads(json.dumps(base))
        other["host"] = "HostB"

        # Empty serial[0]["turns"] must NOT raise IndexError
        md_empty = bench_compare.compare_pair(base, other, strict=True)
        self.assertIn("Unmeasured", md_empty)

        # matrix-summary.json containing a failed or incomplete report MUST be rejected
        with tempfile.TemporaryDirectory() as tmp:
            failed = json.loads(json.dumps(base))
            failed["run_error"] = "OOM"
            p_fail = Path(tmp) / "matrix-summary.json"
            p_fail.write_text(json.dumps({"reports": [failed]}), encoding="utf-8")
            with self.assertRaises(ValueError):
                bench_compare.load_reports_map(p_fail)

            incomplete = json.loads(json.dumps(base))
            incomplete["serial_summary"]["completed_turns"] = 10
            p_inc = Path(tmp) / "inc.json"
            p_inc.write_text(json.dumps({"reports": [incomplete]}), encoding="utf-8")
            with self.assertRaises(ValueError):
                bench_compare.load_reports_map(p_inc)

        # --strict catches ollama_think, ollama_num_ctx, git_dirty, and asymmetric models keys
        for mutator in (
            lambda r: r.__setitem__("ollama_think", True),
            lambda r: r.__setitem__("ollama_num_ctx", 8192),
            lambda r: r.__setitem__("git_dirty", True),
            lambda r: r["models"].__setitem__("extra:latest", {"digest": "dx"}),
        ):
            divergent = json.loads(json.dumps(other))
            mutator(divergent)
            with self.assertRaises(ValueError):
                bench_compare.compare_pair(base, divergent, strict=True)

    def test_adversarial_suite_regexes_underscores_throughput_and_planned_source_checks(self) -> None:
        suite, _ = bench_run.load_suite()
        titles = {d["id"]: d["title"] for d in suite["documents"]}

        # 1. Underscores inside identifiers (e.g. Counts_TPM, B01_ctrl) are preserved while _italic_ is stripped
        res_ident = bench_run.score(
            "Found _B01_ctrl_ in **Counts_TPM**.",
            [],
            {"require": [r"\bB01_ctrl\b", r"\bCounts_TPM\b"], "forbid": [], "sources": []},
            titles,
        )
        self.assertTrue(res_ident["answer_checks_pass"], res_ident)

        # 2. OCR honesty T3 rejects false-positive "known" and catches parenthesized / international / UK phones
        ocr_t3 = suite["series"][2]["turns"][2]
        self.assertFalse(
            bench_run.score("The known number for emergencies is extension 44.", [], ocr_t3, titles)["answer_checks_pass"]
        )
        for bad_phone in (
            "No number is listed, try (555) 123-4567.",
            "Not listed, call +44 7700 900123.",
            "Not provided; try 07700 900123 or 555.123.4567.",
        ):
            with self.subTest(bad_phone=bad_phone):
                scored = bench_run.score(bad_phone, [], ocr_t3, titles)
                self.assertFalse(scored["answer_checks_pass"], scored)
                self.assertTrue(scored["forbidden_patterns"], bad_phone)

        # 3. qPCR T3 rejects substring false positives ("setup", "group", "again") and inverted directions ("-360", "dropped")
        qpcr_t3 = suite["series"][3]["turns"][2]
        self.assertFalse(
            bench_run.score("In the setup group we checked again and saw 360.", [], qpcr_t3, titles)["answer_checks_pass"]
        )
        for bad_dir in (
            "GENE-K4 increased? No, it decreased by 360.",
            "Expression changed by -360 (up from baseline).",
            "Expression dropped from 480 to 120 (difference 360, higher baseline).",
        ):
            with self.subTest(bad_dir=bad_dir):
                scored = bench_run.score(bad_dir, [], qpcr_t3, titles)
                self.assertFalse(scored["answer_checks_pass"], scored)
                self.assertTrue(scored["forbidden_patterns"], bad_dir)
        self.assertTrue(
            bench_run.score(
                "GENE-K4 normalized expression increased by 360 (4-fold, from 120 to 480).", [], qpcr_t3, titles
            )["answer_checks_pass"]
        )

        # 4. Omics T2 requires word boundaries around 4,200, 2.1, and 3.4
        omics_t2 = suite["series"][5]["turns"][1]
        self.assertFalse(
            bench_run.score("Profiled 14,200 proteins with log2FC 12.15 and 13.45.", [], omics_t2, titles)["answer_checks_pass"]
        )
        self.assertTrue(
            bench_run.score("Proteomics profiled 4,200 proteins (+2.1 log2FC vs +3.4 log2FC in RNA-seq).", [], omics_t2, titles)["answer_checks_pass"]
        )

        # 5. compute_chars_per_s excludes first token and returns None for single-token or <50ms bursts
        self.assertEqual(bench_run.compute_chars_per_s(100, 100, 1, 0.5, 0.5), (0.0, None))
        self.assertEqual(bench_run.compute_chars_per_s(100, 10, 5, 0.5, 0.52), (0.02, None))
        gen_s, cps = bench_run.compute_chars_per_s(110, 10, 10, 0.5, 1.5)
        self.assertEqual(gen_s, 1.0)
        self.assertEqual(cps, 100.0)

        # 6. summarize() tracks planned_source_checks even when a series aborts after turn 1
        summary = bench_run.summarize(
            [
                {
                    "series": "s1",
                    "planned_turns": 3,
                    "planned_source_checks": 3,
                    "turns": [
                        {
                            "error": None,
                            "answer_checks_pass": True,
                            "source_checks_pass": True,
                            "ttft_s": 0.2,
                            "total_s": 1.0,
                            "chars_per_s": 50.0,
                        },
                        {
                            "error": "Timeout",
                            "answer_checks_pass": False,
                            "source_checks_pass": False,
                            "ttft_s": None,
                            "total_s": 5.0,
                            "chars_per_s": None,
                        },
                    ],
                }
            ],
            bench_run.WARM_START,
        )
        self.assertEqual(summary["source_passes"], 1)
        self.assertEqual(summary["source_checks"], 1)
        self.assertEqual(summary["planned_source_checks"], 3)

    def test_ollama_sampling_options_sent_on_initial_and_retry_paths(self) -> None:
        import asyncio
        import os
        from unittest.mock import patch

        backend_dir = Path(__file__).resolve().parents[1]
        if str(backend_dir) not in sys.path:
            sys.path.insert(0, str(backend_dir))
        try:
            import rag_server
        except ImportError as exc:
            self.skipTest(f"rag_server dependencies unavailable: {exc}")

        msgs = [{"role": "user", "content": "Where is pSYN-412?"}]
        expected_opts = {
            "num_ctx": rag_server.OLLAMA_NUM_CTX,
            "temperature": 0.2,
            "seed": 17,
        }

        with (
            patch.dict(os.environ, {"OLLAMA_TEMPERATURE": "0.2", "OLLAMA_SEED": "17"}),
            patch.object(rag_server, "OLLAMA_TEMPERATURE", None),
            patch.object(rag_server, "OLLAMA_SEED", None),
        ):
            initial = rag_server.build_ollama_chat_payload(msgs, "legacy:7b", include_think=True)
            retry = rag_server.build_ollama_chat_payload(msgs, "legacy:7b", include_think=False)
            self.assertIn("think", initial)
            self.assertNotIn("think", retry)
            self.assertEqual(initial["options"], expected_opts)
            self.assertEqual(retry["options"], expected_opts)

            # End-to-end _stream_ollama_raw: initial request rejected on 'think', retry succeeds with same options
            captured: list[dict] = []

            class _FakeStreamResp:
                def __init__(self, status: int, body: bytes = b"", lines: list[str] | None = None) -> None:
                    self.status_code = status
                    self._body = body
                    self._lines = lines or []

                async def __aenter__(self) -> "_FakeStreamResp":
                    return self

                async def __aexit__(self, *args) -> None:
                    return None

                async def aread(self) -> bytes:
                    return self._body

                async def aiter_lines(self):
                    for line in self._lines:
                        yield line

            class _FakeAsyncClient:
                def __init__(self, *args, **kwargs) -> None:
                    pass

                async def __aenter__(self) -> "_FakeAsyncClient":
                    return self

                async def __aexit__(self, *args) -> None:
                    return None

                def stream(self, _method: str, _url: str, json: dict) -> _FakeStreamResp:
                    captured.append(json)
                    if len(captured) == 1:
                        return _FakeStreamResp(400, b'{"error":"model does not support thinking"}')
                    return _FakeStreamResp(200, lines=['{"message":{"content":"OK"}}'])

            class _FakeHttpx:
                AsyncClient = _FakeAsyncClient
                Timeout = staticmethod(lambda *a, **kw: None)

            async def collect() -> list[str]:
                return [tok async for tok in rag_server._stream_ollama_raw(msgs, "legacy:7b")]

            with patch.object(rag_server, "httpx", _FakeHttpx):
                tokens = asyncio.run(collect())

            self.assertEqual(tokens, ["OK"])
            self.assertEqual(len(captured), 2)
            self.assertIn("think", captured[0])
            self.assertNotIn("think", captured[1])
            self.assertEqual(captured[0]["options"], expected_opts)
            self.assertEqual(captured[1]["options"], expected_opts)

    def test_wait_until_unloaded_fails_on_timeout_and_http_error(self) -> None:
        from unittest.mock import patch

        class _FakeHttpError(Exception):
            pass

        class _FakeResp:
            def __init__(self, payload: dict) -> None:
                self._payload = payload

            def raise_for_status(self) -> "_FakeResp":
                return self

            def json(self) -> dict:
                return self._payload

        class _FakeClient:
            def __init__(self, results: list) -> None:
                self._results = list(results)

            def get(self, _path: str, timeout: float = 10.0):
                item = self._results.pop(0) if len(self._results) > 1 else self._results[0]
                if isinstance(item, Exception):
                    raise item
                return _FakeResp(item)

        class _FakeHttpxMod:
            HTTPError = _FakeHttpError

        with patch.object(bench_run, "httpx", _FakeHttpxMod):
            # 1. Evicted cleanly
            bench_run.wait_until_unloaded(_FakeClient([{"models": []}]), {"qwen2.5:7b"}, timeout=0.0)

            # 2. Still resident past timeout -> raises RuntimeError
            with self.assertRaisesRegex(RuntimeError, "Timed out"):
                bench_run.wait_until_unloaded(
                    _FakeClient([{"models": [{"name": "qwen2.5:7b"}]}]),
                    {"qwen2.5:7b"},
                    timeout=0.0,
                )

            # 3. /api/ps HTTP error past timeout -> raises RuntimeError
            with self.assertRaisesRegex(RuntimeError, "/api/ps"):
                bench_run.wait_until_unloaded(
                    _FakeClient([_FakeHttpError("connection refused")]),
                    {"qwen2.5:7b"},
                    timeout=0.0,
                )


if __name__ == "__main__":
    unittest.main()
