"""Unified, cross-platform synthetic benchmark kit for the Thistle Lab Wiki RAG backend.

Runs an isolated, loopback-only `rag_server:app` against privacy-safe synthetic fixtures (`suite.json`)
on macOS or Windows. Supports both single-model runs (`--model ... --out report.json`) and full
multi-model matrices (`--models ... --out-dir results/` or `--all-local --out-dir results/`).
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import re
from secrets import token_urlsafe
from statistics import mean, median
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter, sleep
from typing import Any

try:
    import httpx
except ImportError:  # pragma: no cover - optional in pure-stdlib unit test environments
    httpx = None  # type: ignore[assignment]


SUITE_PATH = Path(__file__).with_name("suite.json")
EMBED_MODEL = "bge-m3"
WARM_START = "already_resident"
COLD_START = "model_not_resident"
_ITALIC_UNDERSCORE_RE = re.compile(r"(?<!\w)_|_(?!\w)")


def local_model_name(name: str) -> str:
    clean = (name or "").strip()
    return clean if ":" in clean else f"{clean}:latest"


def is_embedding_model_name(name: str, embed_model: str = EMBED_MODEL) -> bool:
    low = (name or "").strip().lower()
    if not low:
        return True
    base = low.split(":", 1)[0]
    embed_low = (embed_model or "").strip().lower()
    embed_base = embed_low.split(":", 1)[0] if embed_low else ""
    if embed_low and (low == embed_low or base == embed_base):
        return True
    return "embed" in low or base.startswith("bge-") or base == "bge"


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", (text or "").strip().lower()).strip("-")
    return slug or "item"


def compute_lf_sha256(path: Path) -> str:
    """Hash file bytes with CRLF normalized to LF so macOS and Windows compute identical hashes."""
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(raw).hexdigest()


def load_suite(suite_path: Path = SUITE_PATH) -> tuple[dict[str, Any], str]:
    raw_lf = suite_path.read_bytes().replace(b"\r\n", b"\n")
    suite = json.loads(raw_lf.decode("utf-8"))
    source_keys = {
        (doc["id"], section)
        for doc in suite["documents"]
        for section in doc["sections"]
    }
    for series in suite["series"]:
        for turn in series["turns"]:
            unexpected = {tuple(source) for source in turn["sources"]} - source_keys
            if unexpected:
                raise ValueError(f"Unknown fixture citation in {series['id']}: {unexpected}")
            for pattern in turn["require"] + turn.get("forbid", []):
                re.compile(pattern)
    return suite, hashlib.sha256(raw_lf).hexdigest()


def source_url(document_id: str) -> str:
    return f"https://example.invalid/thistle-benchmark/{document_id}"


def write_fixture(export_dir: Path, documents: list[dict[str, Any]]) -> None:
    for doc in documents:
        body = "\n\n".join(f"## {section}\n{text}" for section, text in doc["sections"].items())
        (export_dir / f"{doc['id']}.md").write_text(
            f"---\nid: {doc['id']}\ntitle: {doc['title']}\nurl: {source_url(doc['id'])}\n---\n\n{body}\n",
            encoding="utf-8",
            newline="\n",
        )


def start_backend(
    repo: Path,
    root: Path,
    base_url: str,
    ollama_url: str,
    port: int,
    *,
    num_ctx: int = 16384,
    think: bool = False,
    temperature: float = 0.0,
    seed: int = 42,
) -> tuple[subprocess.Popen[Any], dict[str, str]]:
    token = token_urlsafe(32)
    token_path = root / "token"
    token_path.write_text(token, encoding="ascii")
    env_file = root / ".env"
    settings = {
        "WIKI_EXPORT_DIR": str(root / "export"),
        "RAG_INDEX_DIR": str(root / "index"),
        "AUTH_STATE_FILE": str(root / "unused-auth.json"),
        "LAB_TOKEN_FILE": str(token_path),
        "RAG_SERVER_URL": base_url,
        "WIKI_BASE_URL": "https://example.invalid",
        "OLLAMA_BASE_URL": ollama_url,
        "EMBED_MODEL": EMBED_MODEL,
        "DEFAULT_LOCAL_MODEL": "qwen2.5:7b",
        "OLLAMA_NUM_CTX": str(max(0, int(num_ctx))),
        "OLLAMA_THINK": "true" if think else "false",
        "OLLAMA_TEMPERATURE": str(float(temperature)),
        "OLLAMA_SEED": str(int(seed)),
        "MAX_CONCURRENT_LOCAL_CHATS": "2",
        "ALLOWED_ORIGINS": base_url,
        "ELM_BASE_URL": "http://127.0.0.1:1",
    }
    env_file.write_text(
        "".join(f"{key}={value}\n" for key, value in settings.items()),
        encoding="utf-8",
        newline="\n",
    )
    env = os.environ.copy()
    for key in (*settings, "LAB_ACCESS_TOKEN"):
        env.pop(key, None)
    env.update(RAG_ENV_FILE=str(env_file), NO_PROXY="127.0.0.1,localhost", PYTHONDONTWRITEBYTECODE="1")
    with (root / "backend.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, "-c", (
                "import uvicorn; from rag_server import app, chat; "
                "app.add_api_route('/api/benchmark/chat', chat, methods=['POST']); "
                f"uvicorn.run(app, host='127.0.0.1', port={int(port)})"
            )],
            cwd=repo / "server" / "rag-backend",
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    return process, {"Authorization": f"Bearer {token}"}


def wait_for_backend(client: httpx.Client, process: subprocess.Popen[Any], headers: dict[str, str]) -> dict[str, Any]:
    deadline = perf_counter() + 30
    while perf_counter() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Isolated backend exited with status {process.returncode}.")
        try:
            response = client.get("/api/health", headers=headers, timeout=1)
        except httpx.RequestError:
            sleep(0.2)
            continue
        response.raise_for_status()
        health = response.json()
        if health["indexed_chunks"] != 0 or client.get("/api/health").status_code != 401:
            raise RuntimeError("Isolated backend failed empty-index or authentication check.")
        return health
    raise RuntimeError("Timed out waiting for the isolated backend.")


def reindex(client: httpx.Client, headers: dict[str, str]) -> dict[str, Any]:
    start = perf_counter()
    data = client.post("/api/reindex", headers=headers).raise_for_status().json()
    return {**data, "seconds": round(perf_counter() - start, 3)}


def score(answer: str, sources: list[dict[str, Any]], turn: dict[str, Any], titles: dict[str, str]) -> dict[str, Any]:
    cleaned = _ITALIC_UNDERSCORE_RE.sub("", re.sub(r"[*`]", "", answer))
    normalized = re.sub(r"\s+", " ", cleaned).strip()
    missing_patterns = [rule for rule in turn["require"] if not re.search(rule, normalized, re.IGNORECASE)]
    forbidden_patterns = [rule for rule in turn.get("forbid", []) if re.search(rule, normalized, re.IGNORECASE)]
    expected = [(titles[doc], source_url(doc), section) for doc, section in turn["sources"]]
    observed = [(item.get("title"), item.get("url"), item.get("section")) for item in sources]
    ranks = [observed.index(source) + 1 if source in observed else None for source in expected]
    return {
        "answer_checks_pass": bool(normalized) and not missing_patterns and not forbidden_patterns,
        "missing_patterns": missing_patterns,
        "forbidden_patterns": forbidden_patterns,
        "source_checks_pass": all(rank is not None for rank in ranks) if expected else None,
        "expected_source_ranks": ranks,
    }


def compute_chars_per_s(
    total_chars: int,
    first_token_chars: int,
    token_count: int,
    ttft_s: float | None,
    last_token_s: float | None,
) -> tuple[float, float | None]:
    """Measure post-first-token streaming throughput; return None for single-token or <50ms bursts."""
    if ttft_s is None or last_token_s is None or token_count < 2:
        return 0.0, None
    gen_s = max(0.0, last_token_s - ttft_s)
    post_first_chars = max(0, total_chars - first_token_chars)
    if gen_s < 0.05 or post_first_chars <= 0:
        return round(gen_s, 3), None
    return round(gen_s, 3), round(post_first_chars / gen_s, 1)


def stream_turn(
    client: httpx.Client,
    headers: dict[str, str],
    model: str,
    top_k: int,
    question: str,
    history: list[dict[str, str]],
) -> dict[str, Any]:
    payload = {"query": question, "history": history, "provider": "local", "model": model, "top_k": top_k}
    started = perf_counter()
    ttft: float | None = None
    last_token_s: float | None = None
    first_token_chars = 0
    token_count = 0
    done = False
    error: str | None = None
    pieces: list[str] = []
    sources: list[dict[str, Any]] = []
    try:
        with client.stream("POST", "/api/benchmark/chat", json=payload, headers=headers) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if not line.startswith("data:"):
                    continue
                event = json.loads(line[5:].strip())
                event_type = event["type"]
                if event_type == "sources":
                    sources = event["sources"]
                elif event_type == "token" and event.get("content"):
                    now = perf_counter() - started
                    content = str(event["content"])
                    if ttft is None:
                        ttft = now
                        first_token_chars = len(content)
                    last_token_s = now
                    token_count += 1
                    pieces.append(content)
                elif event_type == "error":
                    error = event.get("message") or "Backend error"
                elif event_type == "done":
                    done = True
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        error = str(exc)

    total_s = perf_counter() - started
    raw_joined = "".join(pieces)
    answer = raw_joined.strip()
    gen_s, chars_per_s = compute_chars_per_s(
        len(raw_joined), first_token_chars, token_count, ttft, last_token_s
    )
    return {
        "ttft_s": round(ttft, 3) if ttft is not None else None,
        "total_s": round(total_s, 3),
        "gen_s": gen_s,
        "chars": len(answer),
        "chars_per_s": chars_per_s,
        "done": done,
        "error": error or (None if done and answer else "Missing completion or answer"),
        "answer": answer,
        "sources": sources,
    }


def run_series(
    base_url: str,
    headers: dict[str, str],
    model: str,
    top_k: int,
    timeout: float,
    series: dict[str, Any],
    titles: dict[str, str],
    barrier: Barrier | None = None,
) -> dict[str, Any]:
    history: list[dict[str, str]] = []
    rows: list[dict[str, Any]] = []
    with httpx.Client(base_url=base_url, trust_env=False, timeout=timeout) as client:
        if barrier:
            barrier.wait(timeout=15)
        for turn in series["turns"]:
            row = stream_turn(client, headers, model, top_k, turn["ask"], history)
            row.update(score(row["answer"], row["sources"], turn, titles))
            row["question"] = turn["ask"]
            rows.append(row)
            if row["error"]:
                break
            history.extend(
                (
                    {"role": "user", "content": turn["ask"]},
                    {"role": "assistant", "content": row["answer"]},
                )
            )
    return {
        "series": series["id"],
        "category": series.get("category", series["id"]),
        "turns": rows,
        "planned_turns": len(series["turns"]),
        "planned_source_checks": sum(1 for turn in series["turns"] if turn.get("sources")),
    }


def model_status(ollama: httpx.Client) -> list[dict[str, Any]]:
    return [
        {key: row.get(key) for key in ("name", "digest", "context_length", "size", "size_vram")}
        for row in ollama.get("/api/ps").raise_for_status().json().get("models", [])
    ]


def unload_model(ollama: httpx.Client, model: str) -> None:
    """Best-effort unload of a chat model between matrix runs so each model gets clean RAM/VRAM."""
    try:
        ollama.post(
            "/api/chat",
            json={"model": model, "messages": [], "keep_alive": 0, "stream": False},
            timeout=15.0,
        )
    except httpx.HTTPError:
        pass


def wait_until_unloaded(ollama: httpx.Client, models_to_clear: set[str], timeout: float = 15.0) -> None:
    """Poll /api/ps until requested chat models have actually been evicted from memory.

    Raises RuntimeError if eviction cannot be confirmed (HTTP error or timeout), so a
    cold benchmark run is never silently labelled as verified.
    """
    if not models_to_clear:
        return
    deadline = perf_counter() + max(0.0, float(timeout))
    last_resident: set[str] = set(models_to_clear)
    http_error = getattr(httpx, "HTTPError", ())
    while True:
        try:
            resident = {row.get("name", "") for row in model_status(ollama)}
        except http_error as exc:
            if perf_counter() >= deadline:
                raise RuntimeError(
                    f"Could not confirm Ollama unload via /api/ps for {sorted(models_to_clear)}: {exc}"
                ) from exc
            sleep(0.25)
            continue
        still_resident = resident & models_to_clear
        if not still_resident:
            return
        last_resident = still_resident
        if perf_counter() >= deadline:
            raise RuntimeError(
                f"Timed out after {timeout:.1f}s waiting for Ollama to unload {sorted(last_resident)} from /api/ps"
            )
        sleep(0.25)


def extract_model_runtime_telemetry(samples: list[dict[str, Any]], model_tag: str) -> dict[str, Any]:
    matching = [row for row in samples if row.get("name") == model_tag]
    contexts = sorted({int(row["context_length"]) for row in matching if row.get("context_length")})
    sizes = [int(row["size"]) for row in matching if row.get("size")]
    vrams = [int(row.get("size_vram") or 0) for row in matching if row.get("size")]
    max_size = max(sizes) if sizes else 0
    max_vram = max(vrams) if vrams else 0
    offload_pct = round(100.0 * max_vram / max_size, 1) if max_size > 0 else 0.0
    return {
        "observed_context_lengths": contexts,
        "size_gb": round(max_size / (1024**3), 2) if max_size else 0.0,
        "size_vram_gb": round(max_vram / (1024**3), 2) if max_size else 0.0,
        "gpu_offload_pct": offload_pct,
    }


def summarize(series_results: list[dict[str, Any]], start_state: str) -> dict[str, Any]:
    rows = [row for series in series_results for row in series["turns"]]
    completed = [row for row in rows if not row["error"]]
    assessed_sources = [row for row in completed if row["source_checks_pass"] is not None]
    planned_source_checks = sum(
        series.get(
            "planned_source_checks",
            sum(1 for t in series["turns"] if t.get("source_checks_pass") is not None),
        )
        for series in series_results
    )
    warm = [row for row in (rows if start_state == WARM_START else rows[1:]) if not row["error"]]
    warm_ttfts = [row["ttft_s"] for row in warm if row["ttft_s"] is not None]
    warm_totals = [row["total_s"] for row in warm]
    warm_cps = [row["chars_per_s"] for row in warm if row.get("chars_per_s") is not None]
    return {
        "planned_turns": sum(series["planned_turns"] for series in series_results),
        "completed_turns": len(completed),
        "answer_passes": sum(bool(row["answer_checks_pass"]) for row in completed),
        "source_passes": sum(bool(row["source_checks_pass"]) for row in assessed_sources),
        "source_checks": len(assessed_sources),
        "planned_source_checks": planned_source_checks,
        "joint_passes": sum(
            bool(row["answer_checks_pass"]) and row["source_checks_pass"] is not False
            for row in completed
        ),
        "median_warm_ttft_s": round(median(warm_ttfts), 3) if warm_ttfts else None,
        "median_warm_total_s": round(median(warm_totals), 3) if warm_totals else None,
        "avg_warm_ttft_s": round(mean(warm_ttfts), 3) if warm_ttfts else None,
        "avg_warm_total_s": round(mean(warm_totals), 3) if warm_totals else None,
        "median_warm_chars_per_s": round(median(warm_cps), 1) if warm_cps else None,
    }


def benchmark_single_model(
    *,
    model_tag: str,
    base_url: str,
    headers: dict[str, str],
    ollama: httpx.Client,
    tags: dict[str, dict[str, Any]],
    suite: dict[str, Any],
    titles: dict[str, str],
    common_meta: dict[str, Any],
    top_k: int,
    repeats: int,
    timeout: float,
    parallel: bool,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        **common_meta,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "model": model_tag,
        "models": {
            tag: tags[tag]
            for tag in (model_tag, local_model_name(EMBED_MODEL))
            if tag in tags
        },
    }
    report["before_chat"] = model_status(ollama)
    report["start_state"] = (
        WARM_START
        if any(row.get("name") == model_tag for row in report["before_chat"])
        else COLD_START
    )
    report["serial"] = []
    ps_samples: list[dict[str, Any]] = list(report["before_chat"])
    for repeat in range(repeats):
        for series in suite["series"]:
            print(f"[{model_tag}] repeat {repeat + 1}/{repeats}: {series['id']} ({series.get('category', '')})", flush=True)
            result = run_series(base_url, headers, model_tag, top_k, timeout, series, titles)
            result["repeat"] = repeat + 1
            result["ollama_ps"] = model_status(ollama)
            ps_samples.extend(result["ollama_ps"])
            report["serial"].append(result)
            passed = sum(
                1 for t in result["turns"]
                if not t["error"] and t["answer_checks_pass"] and t["source_checks_pass"] is not False
            )
            tot_t = round(sum(t["total_s"] for t in result["turns"]), 2)
            print(f"    -> {passed}/{result['planned_turns']} joint pass in {tot_t}s", flush=True)

    report["serial_summary"] = summarize(report["serial"], report["start_state"])

    if parallel:
        print(f"[{model_tag}] parallel 2-client test...", flush=True)
        barrier = Barrier(2)
        started = perf_counter()
        pair = (suite["series"][0], suite["series"][min(3, len(suite["series"]) - 1)])
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = [
                pool.submit(run_series, base_url, headers, model_tag, top_k, timeout, series, titles, barrier)
                for series in pair
            ]
            report["parallel"] = [future.result() for future in pending]
        report["parallel_wall_s"] = round(perf_counter() - started, 3)
        report["parallel_summary"] = summarize(report["parallel"], WARM_START)
        print(
            f"    -> parallel wall={report['parallel_wall_s']}s "
            f"joint={report['parallel_summary']['joint_passes']}/{report['parallel_summary']['planned_turns']}",
            flush=True,
        )

    report["after_chat"] = model_status(ollama)
    ps_samples.extend(report["after_chat"])
    report["runtime_telemetry"] = extract_model_runtime_telemetry(ps_samples, model_tag)
    return report


def render_matrix_markdown(matrix: dict[str, Any]) -> str:
    lines: list[str] = [
        f"# Thistle RAG Unified Benchmark — {matrix['host']}",
        "",
        f"- **Suite:** `{matrix['suite_name']}` (`sha256={matrix['suite_sha256'][:12]}...`)",
        f"- **Commit:** `{matrix['commit'][:7]}` (`git_dirty={matrix['git_dirty']}`)",
        f"- **Platform:** `{matrix['platform']}` (`{matrix['machine']}`, Python `{matrix['python']}`)",
        f"- **Ollama:** `{matrix['ollama_version']}` (`num_ctx={matrix['ollama_num_ctx']}`, `think={matrix['ollama_think']}`)",
        f"- **Retrieval:** `top_k={matrix['top_k']}`, `repeats={matrix['repeats']}`, `parallel={matrix['parallel']}`",
        f"- **Index build (`{EMBED_MODEL}`):** clean `{matrix['clean_build']['seconds']:.3f}s` "
        f"(`{matrix['clean_build']['indexed_chunks']}` chunks), incremental `{matrix['incremental_build']['seconds']:.3f}s` "
        f"(`{matrix['incremental_build']['reused_chunks']}` reused / `{matrix['incremental_build']['embedded_chunks']}` embedded)",
        "",
        "## Model Scoreboard",
        "",
        "| Model | Cold TTFT / Total | Warm Med TTFT | Warm Med Total | Warm Med Chars/s | Answer | Source | Joint | 2-Client Wall (Joint) | VRAM / Total (GPU %) | Ctx |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | ---: |",
    ]

    for rep in matrix["reports"]:
        if rep.get("run_error") and "serial_summary" not in rep:
            lines.append(
                f"| `{rep['model']}` | ERROR | — | — | — | — | — | **ERROR** | — | — | — |"
            )
            continue
        s = rep["serial_summary"]
        tel = rep.get("runtime_telemetry", {})
        if rep["start_state"] == COLD_START and rep["serial"] and rep["serial"][0]["turns"]:
            t0 = rep["serial"][0]["turns"][0]
            cold_str = f"{t0['ttft_s']:.2f}s / {t0['total_s']:.2f}s" if t0["ttft_s"] is not None else f"ERR / {t0['total_s']:.2f}s"
        else:
            cold_str = "Resident"
        w_ttft = f"{s['median_warm_ttft_s']:.3f}s" if s["median_warm_ttft_s"] is not None else "—"
        w_tot = f"{s['median_warm_total_s']:.3f}s" if s["median_warm_total_s"] is not None else "—"
        w_cps = f"{s['median_warm_chars_per_s']:.1f}" if s.get("median_warm_chars_per_s") is not None else "—"
        par_str = "—"
        if "parallel_summary" in rep:
            ps = rep["parallel_summary"]
            par_str = f"{rep['parallel_wall_s']:.2f}s ({ps['joint_passes']}/{ps['planned_turns']})"
        vram_str = f"{tel.get('size_vram_gb', 0):.2f} / {tel.get('size_gb', 0):.2f} GB ({tel.get('gpu_offload_pct', 0):.0f}%)"
        ctxs = tel.get("observed_context_lengths") or []
        ctx_str = ",".join(str(c) for c in ctxs) if ctxs else "—"
        src_denom = s.get("planned_source_checks", s["source_checks"])
        lines.append(
            f"| `{rep['model']}` | {cold_str} | {w_ttft} | {w_tot} | {w_cps} "
            f"| {s['answer_passes']}/{s['planned_turns']} "
            f"| {s['source_passes']}/{src_denom} "
            f"| **{s['joint_passes']}/{s['planned_turns']}** "
            f"| {par_str} | {vram_str} | {ctx_str} |"
        )

    # Per-category capability breakdown
    if matrix["reports"]:
        lines.extend(["", "## Capability Breakdown (Joint Passes / Total Latency)", ""])
        header = "| Category (`series`) | " + " | ".join(f"`{r['model']}`" for r in matrix["reports"]) + " |"
        sep = "| --- | " + " | ".join("---:" for _ in matrix["reports"]) + " |"
        lines.extend([header, sep])
        for sid, cat in matrix["categories"]:
            cells = []
            for rep in matrix["reports"]:
                if rep.get("run_error") and not rep.get("serial"):
                    cells.append("ERR")
                    continue
                matching = [s for s in rep.get("serial") or [] if s["series"] == sid]
                turns = [t for s in matching for t in s["turns"]]
                planned = sum(s["planned_turns"] for s in matching)
                passed = sum(
                    1 for t in turns
                    if not t["error"] and t["answer_checks_pass"] and t["source_checks_pass"] is not False
                )
                secs = sum(t["total_s"] for t in turns)
                cells.append(f"{passed}/{planned} ({secs:.1f}s)")
            lines.append(f"| {cat} (`{sid}`) | " + " | ".join(cells) + " |")

    return "\n".join(lines) + "\n"


def resolve_default_repo() -> Path:
    # server/rag-backend/benchmark/run.py -> repo root is parents[3]
    return Path(__file__).resolve().parents[3]


def _write_json(path: Path, data: Any, overwrite: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "w" if overwrite else "x"
    with path.open(mode, encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")


def _write_text(path: Path, text: str, overwrite: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "w" if overwrite else "x"
    with path.open(mode, encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _check_output_collisions(paths: list[Path], overwrite: bool) -> None:
    if overwrite:
        return
    existing = [str(p) for p in paths if p.exists()]
    if existing:
        raise FileExistsError(
            f"Refusing to overwrite existing output file(s) without --overwrite: {', '.join(existing)}"
        )


def _dump_backend_log_tail(root: Path, max_lines: int = 40) -> None:
    log_path = root / "backend.log"
    if not log_path.is_file():
        return
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    if lines:
        print(f"--- tail of {log_path.name} ({min(len(lines), max_lines)} lines) ---", file=sys.stderr)
        for line in lines[-max_lines:]:
            print(line, file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    if httpx is None:
        raise RuntimeError("httpx is required to run the benchmark runner.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=resolve_default_repo(), help="Thistle repo root (defaults to auto-detected repo).")
    parser.add_argument("--host-label", required=True, help="Host name in report, e.g. MacStudio or GeekomA8.")
    parser.add_argument("--model", default="", help="Single Ollama model tag (compatible with single-report mode).")
    parser.add_argument("--models", nargs="+", default=None, help="One or more Ollama model tags to benchmark sequentially.")
    parser.add_argument("--all-local", action="store_true", help="Benchmark all installed non-embedding Ollama models.")
    parser.add_argument("--out", type=Path, default=None, help="Output JSON path (single-model mode).")
    parser.add_argument("--out-dir", type=Path, default=None, help="Output directory for per-model JSONs + matrix summary.")
    parser.add_argument("--overwrite", action="store_true", help="Allow overwriting existing output files.")
    parser.add_argument("--port", type=int, default=8766, help="Unused loopback port for the temporary backend.")
    parser.add_argument("--ollama-port", type=int, default=11434)
    parser.add_argument("--top-k", type=int, choices=range(1, 21), default=6)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=240.0, help="HTTP timeout in seconds per request.")
    parser.add_argument("--num-ctx", type=int, default=16384, help="OLLAMA_NUM_CTX passed to isolated backend (0 = Ollama default).")
    parser.add_argument("--temperature", type=float, default=0.0, help="Sampling temperature passed to isolated backend (default: 0.0 for deterministic scoring).")
    parser.add_argument("--seed", type=int, default=42, help="Random seed passed to isolated backend (default: 42).")
    parser.add_argument("--think", action="store_true", help="Enable thinking tokens (default: disabled for RAG speed/consistency).")
    parser.add_argument("--parallel", action="store_true", help="Also run two full conversations concurrently.")
    parser.add_argument("--keep-resident", action="store_true", help="Do not unload previous model between models in a multi-model run.")
    parser.add_argument("--allow-dirty", action="store_true", help="Allow running with uncommitted tracked git changes.")
    args = parser.parse_args(argv)

    if args.repeats < 1 or args.timeout <= 0:
        parser.error("--repeats and --timeout must be positive.")
    if not (1024 <= args.port <= 65535 and 1024 <= args.ollama_port <= 65535) or args.port == args.ollama_port:
        parser.error("Use distinct loopback ports in the range 1024-65535.")
    if not args.out and not args.out_dir:
        parser.error("Specify either --out <file.json> or --out-dir <dir>.")

    repo = args.repo.resolve()
    repo_suite = repo / "server" / "rag-backend" / "benchmark" / "suite.json"
    suite_path = repo_suite if repo_suite.is_file() else SUITE_PATH
    suite, suite_sha = load_suite(suite_path)
    commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    git_dirty = bool(
        subprocess.check_output(
            ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=no"],
            text=True,
        ).strip()
    )
    if git_dirty and not args.allow_dirty:
        raise RuntimeError("Benchmark requires a clean git checkout (or pass --allow-dirty for local dev runs).")

    ollama_url = f"http://127.0.0.1:{args.ollama_port}"
    base_url = f"http://127.0.0.1:{args.port}"
    titles = {doc["id"]: doc["title"] for doc in suite["documents"]}

    with httpx.Client(base_url=ollama_url, trust_env=False, timeout=15.0) as ollama:
        ollama_version = ollama.get("/api/version").raise_for_status().json()["version"]
        tags = {row["name"]: row for row in ollama.get("/api/tags").raise_for_status().json()["models"]}

        embed_tag = local_model_name(EMBED_MODEL)
        if embed_tag not in tags:
            raise RuntimeError(f"Embedding model '{embed_tag}' not found in Ollama /api/tags.")

        requested_models: list[str] = []
        if args.all_local:
            requested_models = [
                name for name in tags
                if not is_embedding_model_name(name, embed_model=EMBED_MODEL)
            ]
        elif args.models:
            requested_models = [local_model_name(m) for m in args.models]
        elif args.model:
            requested_models = [local_model_name(args.model)]
        else:
            requested_models = ["qwen2.5:7b"]

        if not requested_models:
            raise RuntimeError("No local chat models found to benchmark.")
        missing = [m for m in requested_models if m not in tags]
        if missing:
            raise RuntimeError(f"Requested models not installed in Ollama: {missing}. Installed: {sorted(tags)}")
        if args.out and len(requested_models) > 1:
            parser.error("Use --out-dir when benchmarking multiple models.")

        # Validate output path collisions upfront before spending minutes running models
        planned_outputs: list[Path] = []
        if args.out:
            planned_outputs.append(args.out)
        elif args.out_dir:
            planned_outputs.extend(
                args.out_dir / f"{slugify(args.host_label)}-{slugify(model_tag)}.json"
                for model_tag in requested_models
            )
            planned_outputs.extend([args.out_dir / "matrix-summary.json", args.out_dir / "matrix-summary.md"])
        _check_output_collisions(planned_outputs, overwrite=args.overwrite)

        with TemporaryDirectory(prefix="thistle-bench-") as scratch:
            root = Path(scratch)
            export_dir = root / "export"
            export_dir.mkdir()
            write_fixture(export_dir, suite["documents"])
            process, headers = start_backend(
                repo,
                root,
                base_url,
                ollama_url,
                args.port,
                num_ctx=args.num_ctx,
                think=args.think,
                temperature=args.temperature,
                seed=args.seed,
            )
            try:
                with httpx.Client(base_url=base_url, trust_env=False, timeout=args.timeout) as client:
                    health = wait_for_backend(client, process, headers)
                    clean_build = reindex(client, headers)
                    first_doc = export_dir / f"{suite['documents'][0]['id']}.md"
                    with first_doc.open("a", encoding="utf-8", newline="\n") as out:
                        out.write("\nThe fictional inventory revision is BENCH-002.\n")
                    incremental_build = reindex(client, headers)

                expected_chunks = sum(len(doc["sections"]) for doc in suite["documents"])
                if (
                    clean_build["indexed_chunks"],
                    clean_build["embedded_chunks"],
                    clean_build["reused_chunks"],
                ) != (expected_chunks, expected_chunks, 0):
                    raise RuntimeError(
                        f"Clean index counts {clean_build} did not match {expected_chunks}-chunk fixture."
                    )
                if (
                    incremental_build["indexed_chunks"],
                    incremental_build["embedded_chunks"],
                    incremental_build["reused_chunks"],
                ) != (expected_chunks, 1, expected_chunks - 1):
                    raise RuntimeError(
                        f"Incremental index counts {incremental_build} should embed exactly 1 changed chunk."
                    )

                common_meta: dict[str, Any] = {
                    "suite_name": suite.get("suite_name", "thistle-rag-unified"),
                    "suite_sha256": suite_sha,
                    "commit": commit,
                    "git_dirty": git_dirty,
                    "host": args.host_label,
                    "platform": platform.platform(),
                    "machine": platform.machine(),
                    "python": platform.python_version(),
                    "ollama_version": ollama_version,
                    "ollama_num_ctx": health.get("ollama_num_ctx", args.num_ctx),
                    "ollama_think": health.get("ollama_think", args.think),
                    "ollama_temperature": args.temperature,
                    "ollama_seed": args.seed,
                    "top_k": args.top_k,
                    "repeats": args.repeats,
                    "parallel_enabled": args.parallel,
                    "packages": {name: version(name) for name in ("fastapi", "uvicorn", "httpx", "numpy")},
                    "clean_build": clean_build,
                    "incremental_build": incremental_build,
                }

                reports: list[dict[str, Any]] = []
                for model_tag in requested_models:
                    try:
                        if not args.keep_resident:
                            # Unload any non-embedding resident models and wait until evicted from /api/ps
                            to_clear: set[str] = set()
                            for resident in model_status(ollama):
                                rname = resident.get("name", "")
                                if rname and not is_embedding_model_name(rname, embed_model=EMBED_MODEL):
                                    unload_model(ollama, rname)
                                    to_clear.add(rname)
                            wait_until_unloaded(ollama, to_clear)

                        rep = benchmark_single_model(
                            model_tag=model_tag,
                            base_url=base_url,
                            headers=headers,
                            ollama=ollama,
                            tags=tags,
                            suite=suite,
                            titles=titles,
                            common_meta=common_meta,
                            top_k=args.top_k,
                            repeats=args.repeats,
                            timeout=args.timeout,
                            parallel=args.parallel,
                        )
                    except Exception as exc:
                        print(f"[{model_tag}] benchmark failed: {exc}", file=sys.stderr, flush=True)
                        _dump_backend_log_tail(root)
                        rep = {
                            **common_meta,
                            "started_utc": datetime.now(timezone.utc).isoformat(),
                            "model": model_tag,
                            "run_error": str(exc),
                        }
                    reports.append(rep)
                    if args.out:
                        _write_json(args.out, rep, overwrite=args.overwrite)
                        print(f"Wrote report: {args.out}", flush=True)
                    elif args.out_dir:
                        fname = f"{slugify(args.host_label)}-{slugify(model_tag)}.json"
                        out_path = args.out_dir / fname
                        _write_json(out_path, rep, overwrite=args.overwrite)
                        print(f"Wrote model report: {out_path}", flush=True)
            except Exception:
                _dump_backend_log_tail(root)
                raise
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()

    if args.out_dir:
        matrix_payload = {
            "started_utc": datetime.now(timezone.utc).isoformat(),
            "suite_name": suite.get("suite_name", "thistle-rag-unified"),
            "suite_sha256": suite_sha,
            "commit": commit,
            "git_dirty": git_dirty,
            "host": args.host_label,
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "ollama_version": ollama_version,
            "ollama_num_ctx": common_meta["ollama_num_ctx"],
            "ollama_think": common_meta["ollama_think"],
            "top_k": args.top_k,
            "repeats": args.repeats,
            "parallel": args.parallel,
            "clean_build": clean_build,
            "incremental_build": incremental_build,
            "categories": [(s["id"], s.get("category", s["id"])) for s in suite["series"]],
            "models": requested_models,
            "reports": reports,
        }
        _write_json(args.out_dir / "matrix-summary.json", matrix_payload, overwrite=args.overwrite)
        md = render_matrix_markdown(matrix_payload)
        md_path = args.out_dir / "matrix-summary.md"
        _write_text(md_path, md, overwrite=args.overwrite)
        print(f"Wrote matrix summary: {md_path}", flush=True)
        print("\n" + md)
    else:
        if "serial_summary" in reports[0]:
            print(json.dumps(reports[0]["serial_summary"], indent=2))
            if args.parallel and "parallel_summary" in reports[0]:
                print(json.dumps(reports[0]["parallel_summary"], indent=2))
        else:
            print(json.dumps({"model": reports[0]["model"], "run_error": reports[0].get("run_error")}, indent=2))

    any_incomplete = any(
        bool(rep.get("run_error"))
        or "serial_summary" not in rep
        or rep["serial_summary"]["completed_turns"] != rep["serial_summary"]["planned_turns"]
        or (
            "parallel_summary" in rep
            and rep["parallel_summary"]["completed_turns"] != rep["parallel_summary"]["planned_turns"]
        )
        for rep in reports
    )
    return int(any_incomplete)


if __name__ == "__main__":
    sys.exit(main())
