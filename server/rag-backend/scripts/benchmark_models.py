"""Multi-turn speed and answer-quality benchmark for local Ollama models via Lab Wiki RAG /api/chat.

Usage:
    python scripts/benchmark_models.py --questions C:\\wiki-sync-data\\benchmark_questions.json ^
        --out-md C:\\wiki-sync-data\\benchmark_results.md ^
        --out-json C:\\wiki-sync-data\\benchmark_results.json

Questions JSON schema:
    [
      {
        "id": "inventory_plasmid",
        "category": "Inventory (Table/Excel)",
        "turns": [
          "Initial question about a plasmid or primer in an Excel attachment...",
          "Follow-up question referencing the first answer..."
        ]
      }
    ]
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx


DEFAULT_QUESTIONS: list[dict[str, Any]] = [
    {
        "id": "inventory_lookup",
        "category": "Inventory (Table/Excel)",
        "turns": [
            "List any plasmid or primer databases available in the Lab Wiki and summarize what columns they track.",
            "Give 3 concrete entries from the first database you cited, including exact IDs or sequences.",
        ],
    },
    {
        "id": "protocol_lookup",
        "category": "Lab Protocol",
        "turns": [
            "Find a cell culture, transformation, or staining protocol in the Lab Wiki and summarize the key steps.",
            "What specific reagent concentrations, incubation times, or temperatures are required in that protocol?",
        ],
    },
    {
        "id": "attachment_data",
        "category": "Attachments & Outputs",
        "turns": [
            "Find an RT-qPCR, titration, or sequencing analysis attachment in the Lab Wiki and report the main target or sample findings.",
            "Which wiki page hosts that attachment, and what controls or samples were included?",
        ],
    },
    {
        "id": "cross_comparison",
        "category": "Cross-Document Comparison",
        "turns": [
            "Compare two assays or cell-line experiments in the Lab Wiki that study similar targets or viruses.",
            "Summarize the main similarities and differences in a concise markdown table with citations.",
        ],
    },
]


def _load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def _read_token(token_file: Path) -> str:
    env_tok = os.getenv("LAB_ACCESS_TOKEN", "").lstrip("\ufeff").strip()
    if env_tok:
        return env_tok
    if not token_file.is_file():
        raise FileNotFoundError(f"Lab token file not found: {token_file}")
    return token_file.read_text(encoding="utf-8-sig").lstrip("\ufeff").strip()


def _stream_chat_turn(
    client: httpx.Client,
    base_url: str,
    headers: dict[str, str],
    model: str,
    query: str,
    history: list[dict[str, str]],
    top_k: int,
) -> dict[str, Any]:
    payload = {
        "query": query,
        "history": history,
        "provider": "local",
        "model": model,
        "top_k": top_k,
    }
    t0 = time.perf_counter()
    ttft: float | None = None
    tokens: list[str] = []
    sources: list[dict[str, Any]] = []
    error_msg: str | None = None
    done_seen = False

    with client.stream(
        "POST",
        f"{base_url}/api/chat",
        headers=headers,
        json=payload,
        timeout=httpx.Timeout(600.0, connect=15.0),
    ) as res:
        res.raise_for_status()
        for raw_line in res.iter_lines():
            line = raw_line.strip()
            if not line or not line.startswith("data:"):
                continue
            try:
                evt = json.loads(line[5:].strip())
            except json.JSONDecodeError:
                continue
            etype = evt.get("type")
            if etype == "sources":
                sources = evt.get("sources") or []
            elif etype == "token":
                chunk = str(evt.get("content") or "")
                if chunk:
                    if ttft is None:
                        ttft = time.perf_counter() - t0
                    tokens.append(chunk)
            elif etype == "error":
                error_msg = str(evt.get("message") or "Unknown error")
            elif etype == "done":
                done_seen = True

    if not done_seen and error_msg is None:
        error_msg = "Stream ended before the completion event."

    total_s = time.perf_counter() - t0
    answer = "".join(tokens).strip()
    gen_s = max(0.001, total_s - (ttft if ttft is not None else total_s))
    return {
        "query": query,
        "ttft_s": round(ttft, 2) if ttft is not None else None,
        "total_s": round(total_s, 2),
        "gen_s": round(gen_s, 2),
        "chars": len(answer),
        "chunks_emitted": len(tokens),
        "chars_per_s": round(len(answer) / gen_s, 1) if answer else 0.0,
        "source_count": len(sources),
        "source_titles": [s.get("title", "") for s in sources[:5]],
        "answer": answer,
        "error": error_msg,
        "done": done_seen,
    }


def _render_markdown(report: dict[str, Any]) -> str:
    lines: list[str] = [
        "# Lab Wiki RAG — Local Ollama Model Benchmark",
        "",
        f"- **Timestamp (UTC):** {report['timestamp_utc']}",
        f"- **RAG Server:** `{report['base_url']}` (`indexed_chunks={report['health'].get('indexed_chunks')}`)",
        f"- **Top-K Retrieval:** `{report['top_k']}`",
        f"- **Models Tested:** {', '.join(f'`{m}`' for m in report['models'])}",
        "",
        "## Speed Summary (All Turns)",
        "",
        "| Model | Turns OK | Avg TTFT (s) | Avg Total (s) | Median Total (s) | Avg Chars | Avg Gen Speed (chars/s) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for m in report["models"]:
        s = report["summary"][m]
        lines.append(
            f"| `{m}` | {s['ok_turns']}/{s['total_turns']} | {s['avg_ttft_s']} | {s['avg_total_s']} "
            f"| {s['median_total_s']} | {s['avg_chars']} | {s['avg_chars_per_s']} |"
        )

    lines.extend(["", "## Per-Series Latency Breakdown", ""])
    for series in report["questions"]:
        sid = series["id"]
        cat = series.get("category", sid)
        lines.append(f"### {cat} (`{sid}`)")
        lines.append("")
        for t_idx, q in enumerate(series["turns"]):
            turn_label = "Initial" if t_idx == 0 else f"Follow-up {t_idx}"
            lines.append(f"**{turn_label}:** {q}")
            lines.append("")
            lines.append("| Model | TTFT (s) | Total (s) | Chars | Chars/s | Top Sources | Answer Preview |")
            lines.append("| --- | ---: | ---: | ---: | ---: | --- | --- |")
            for m in report["models"]:
                turn_res = report["results"][m][sid][t_idx]
                src_str = "; ".join(turn_res["source_titles"][:2]).replace("|", "/")
                preview = (turn_res["answer"] or turn_res["error"] or "").replace("\r", " ").replace("\n", " ").replace("|", "/")
                if len(preview) > 220:
                    preview = preview[:217] + "..."
                lines.append(
                    f"| `{m}` | {turn_res['ttft_s']} | {turn_res['total_s']} | {turn_res['chars']} "
                    f"| {turn_res['chars_per_s']} | {src_str} | {preview} |"
                )
            lines.append("")

    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark local Ollama models on multi-turn Lab Wiki RAG series.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="RAG server base URL.")
    parser.add_argument("--env-file", default=os.getenv("RAG_ENV_FILE", r"C:\wiki-sync-data\.env"))
    parser.add_argument("--token-file", default="", help="Override path to lab_token.txt.")
    parser.add_argument("--models", nargs="*", default=None, help="Explicit list of local Ollama model tags.")
    parser.add_argument("--questions", default="", help="Path to JSON file of question series.")
    parser.add_argument("--top-k", type=int, default=8, help="Number of RAG chunks retrieved per turn.")
    parser.add_argument("--warmup", action="store_true", help="Run a short warm-up turn per model before timing.")
    parser.add_argument("--out-json", default="", help="Write full JSON benchmark results to this path.")
    parser.add_argument("--out-md", default="", help="Write Markdown comparison report to this path.")
    args = parser.parse_args()

    _load_env_file(Path(args.env_file))
    token_path = Path(args.token_file) if args.token_file else Path(os.getenv("LAB_TOKEN_FILE", r"C:\wiki-sync-data\lab_token.txt"))
    token = _read_token(token_path)
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    base_url = args.base_url.rstrip("/")

    questions = DEFAULT_QUESTIONS
    if args.questions:
        questions = json.loads(Path(args.questions).read_text(encoding="utf-8-sig"))

    with httpx.Client() as client:
        health = client.get(f"{base_url}/api/health", headers=headers, timeout=10.0)
        health.raise_for_status()
        health_data = health.json()

        if args.models:
            models = args.models
        else:
            mres = client.get(f"{base_url}/api/models", headers=headers, timeout=15.0)
            mres.raise_for_status()
            models = mres.json().get("local_models") or []

        if not models:
            raise RuntimeError("No local models found to benchmark.")

        print(f"Benchmarking {len(models)} models on {len(questions)} multi-turn series: {models}", flush=True)
        all_results: dict[str, dict[str, list[dict[str, Any]]]] = {}
        summary: dict[str, dict[str, Any]] = {}

        for model in models:
            print(f"\n=== Model: {model} ===", flush=True)
            if args.warmup:
                print("  [warmup] loading model into Ollama...", flush=True)
                _stream_chat_turn(client, base_url, headers, model, "Say ready.", [], top_k=1)

            model_res: dict[str, list[dict[str, Any]]] = {}
            ttfts: list[float] = []
            totals: list[float] = []
            char_counts: list[int] = []
            speeds: list[float] = []
            ok_turns = 0
            total_turns = 0

            for series in questions:
                sid = series["id"]
                history: list[dict[str, str]] = []
                series_turns: list[dict[str, Any]] = []
                for idx, q in enumerate(series["turns"]):
                    total_turns += 1
                    print(f"  [{sid} turn {idx + 1}] {q[:70]}...", flush=True)
                    turn = _stream_chat_turn(client, base_url, headers, model, q, history, top_k=args.top_k)
                    series_turns.append(turn)
                    print(
                        f"    -> TTFT={turn['ttft_s']}s total={turn['total_s']}s "
                        f"chars={turn['chars']} ({turn['chars_per_s']} c/s) err={turn['error']}",
                        flush=True,
                    )
                    if not turn["error"] and turn["answer"]:
                        ok_turns += 1
                        if turn["ttft_s"] is not None:
                            ttfts.append(turn["ttft_s"])
                        totals.append(turn["total_s"])
                        char_counts.append(turn["chars"])
                        speeds.append(turn["chars_per_s"])
                        history.append({"role": "user", "content": q})
                        history.append({"role": "assistant", "content": turn["answer"]})
                model_res[sid] = series_turns

            all_results[model] = model_res
            summary[model] = {
                "ok_turns": ok_turns,
                "total_turns": total_turns,
                "avg_ttft_s": round(statistics.mean(ttfts), 2) if ttfts else None,
                "avg_total_s": round(statistics.mean(totals), 2) if totals else None,
                "median_total_s": round(statistics.median(totals), 2) if totals else None,
                "avg_chars": round(statistics.mean(char_counts), 1) if char_counts else 0,
                "avg_chars_per_s": round(statistics.mean(speeds), 1) if speeds else 0.0,
            }

    report = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "base_url": base_url,
        "top_k": args.top_k,
        "health": health_data,
        "models": models,
        "questions": questions,
        "summary": summary,
        "results": all_results,
    }
    md = _render_markdown(report)

    if args.out_json:
        Path(args.out_json).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nWrote JSON report: {args.out_json}", flush=True)
    if args.out_md:
        Path(args.out_md).write_text(md, encoding="utf-8")
        print(f"Wrote Markdown report: {args.out_md}", flush=True)
    else:
        print("\n" + md)


if __name__ == "__main__":
    main()
