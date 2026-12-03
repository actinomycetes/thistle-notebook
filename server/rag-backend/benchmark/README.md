# Thistle RAG Unified Cross-Platform Benchmark Kit

A single, privacy-safe benchmark kit that compares **multiple local Ollama models** and **multiple hosts** (e.g., Apple Silicon Mac Studio vs. Windows Geekom A8) on the real Lab Wiki RAG backend (`rag_server.py`) with zero private wiki data and zero SSO setup.

## What It Tests

The kit boots an isolated loopback-only `rag_server:app` instance (`127.0.0.1:8766`) inside a temporary directory with a disposable Bearer token, indexes 8 synthetic lab documents (`13` chunks across `suite.json`) with `bge-m3`, verifies both **clean** and **incremental** index builds, and runs **6 multi-turn conversations (18 turns)** plus an optional **2-client parallel concurrency run**:

| Series | Capability Tested | Turns |
| --- | --- | ---: |
| `inventory_excel` | Multi-sheet Excel table lookup & similar ID disambiguation (`pSYN-412` vs `pSYN-421`, `HEK-SYN-A3` vs `HEK-SYN-A8`) | 3 |
| `protocol_and_safety` | Multi-page PDF lab protocol (concentrations, timing, decontamination, biosafety contact) | 3 |
| `scanned_ocr_and_honesty` | Scanned OCR attachment extraction + unanswerable question honesty check (no hallucinated phone number) | 3 |
| `quantitative_qpcr_workbook` | Multi-sheet numeric qPCR assay lookup + exact arithmetic synthesis (`480 - 120 = 360`) | 3 |
| `slide_deck_briefing` | PowerPoint briefing milestones, validation hold procedure, and resumption approver | 3 |
| `omics_comparison_and_switch` | Summarized large-omics dataset discovery (`24,800 x 64`), cross-document RNA-seq vs proteomics comparison, and multi-turn topic switch | 3 |

For every turn, the runner records:
- **Cold & warm TTFT**, **total latency**, **generation throughput (`chars/s`)**, and **2-client parallel wall time**
- **Automated accuracy checks**: required/forbidden regex assertions, exact `(title, url, section)` citation ranks, joint pass score, and SSE `done` completion verification
- **Runtime provenance**: LF-normalized `suite_sha256` (identical on macOS and Windows), git commit, Ollama version, full model digests, `OLLAMA_NUM_CTX`, `OLLAMA_THINK`, and `ollama /api/ps` telemetry (`context_length`, `size_vram`, GPU offload %)

## Prerequisites

1. Python environment with `server/rag-backend/requirements.txt` installed.
2. Local Ollama running on `127.0.0.1:11434` with `bge-m3` and the chat models you want to compare pulled (e.g., `qwen2.5:7b`, `qwen2.5:14b`, `phi4:14b`, `gemma4:12b`, `gemma4:26b`).
3. On Windows hosts with AMD/Intel integrated GPUs (e.g., Geekom A8 Radeon 780M), enable Vulkan offload before starting Ollama:
   ```powershell
   [Environment]::SetEnvironmentVariable("OLLAMA_IGPU_ENABLE", "1", "User")
   [Environment]::SetEnvironmentVariable("OLLAMA_CONTEXT_LENGTH", "16384", "User")
   ```

## Quick Start

### Run full multi-model matrix on macOS (Mac Studio / Codex)

```bash
git pull --ff-only origin main
python3 server/rag-backend/benchmark/run.py \
  --host-label MacStudio \
  --models qwen2.5:7b qwen2.5:14b phi4:14b gemma4:12b gemma4:26b \
  --parallel \
  --out-dir /tmp/thistle-bench-mac
```

*(Tip: use `--all-local` instead of `--models ...` to automatically benchmark every non-embedding chat model installed in Ollama.)*

### Run full multi-model matrix on Windows (Geekom A8)

```powershell
C:\wiki-sync\venv\Scripts\python.exe C:\thistle-notebook\server\rag-backend\benchmark\run.py `
  --host-label GeekomA8 `
  --models qwen2.5:7b qwen2.5:14b phi4:14b gemma4:12b gemma4:26b `
  --parallel `
  --out-dir C:\wiki-sync-data\benchmark-a8
```

### Run a single model (single JSON output)

```bash
python3 server/rag-backend/benchmark/run.py \
  --host-label MacStudio \
  --model qwen2.5:7b \
  --parallel \
  --out /tmp/mac-qwen25-7b.json
```

## Comparing Two Hosts

Pass either two individual model JSON files **or** two host result directories (`matrix-summary.json`) to `compare.py`:

```bash
# Compare entire model matrices across Mac Studio and Geekom A8:
python3 server/rag-backend/benchmark/compare.py /tmp/thistle-bench-mac /tmp/thistle-bench-a8

# Or compare a single model strictly (fails on commit, suite, digest, or context mismatch):
python3 server/rag-backend/benchmark/compare.py --strict mac-qwen25-7b.json a8-qwen25-7b.json
```

## Notes

- Keep generated result directories outside the repository (e.g., `/tmp/thistle-bench-mac` or `C:\wiki-sync-data\benchmark-a8`).
- Both hosts default to `--num-ctx 16384`, `--top-k 6`, and thinking disabled (`OLLAMA_THINK=false`) so comparisons are apples-to-apples and Gemma 4 / Qwen 2.5 / Phi-4 run cleanly.
