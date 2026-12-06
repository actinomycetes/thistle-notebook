"""Compare Thistle RAG benchmark reports across two hosts (single model JSONs or full host directories)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any


def observed_contexts(report: dict[str, Any], tag: str) -> set[int]:
    samples: list[dict[str, Any]] = list(report.get("before_chat") or []) + list(report.get("after_chat") or [])
    for series in report.get("serial") or []:
        samples.extend(series.get("ollama_ps") or [])
    return {
        int(row["context_length"])
        for row in samples
        if row.get("name") == tag and row.get("context_length")
    }


def observed_vram(report: dict[str, Any], tag: str) -> tuple[float, float, float]:
    tel = report.get("runtime_telemetry")
    if tel and "size_gb" in tel:
        return float(tel.get("size_vram_gb", 0.0)), float(tel.get("size_gb", 0.0)), float(tel.get("gpu_offload_pct", 0.0))
    samples: list[dict[str, Any]] = list(report.get("before_chat") or []) + list(report.get("after_chat") or [])
    for series in report.get("serial") or []:
        samples.extend(series.get("ollama_ps") or [])
    matching = [row for row in samples if row.get("name") == tag and row.get("size")]
    if not matching:
        return 0.0, 0.0, 0.0
    max_size = max(int(row["size"]) for row in matching)
    max_vram = max(int(row.get("size_vram") or 0) for row in matching)
    pct = round(100.0 * max_vram / max_size, 1) if max_size > 0 else 0.0
    return round(max_vram / (1024**3), 2), round(max_size / (1024**3), 2), pct


def validate_report(report: dict[str, Any], label: str) -> dict[str, Any]:
    if not isinstance(report, dict):
        raise ValueError(f"{label} is not a valid report object.")
    if report.get("run_error"):
        raise ValueError(f"{label} failed: {report['run_error']}")
    for key in ("serial_summary", "parallel_summary"):
        summary = report.get(key)
        if summary and summary["completed_turns"] != summary["planned_turns"]:
            raise ValueError(f"{label} has incomplete turns in {key}.")
    return report


def read_report(path: Path) -> dict[str, Any]:
    report = json.loads(path.read_text(encoding="utf-8"))
    return validate_report(report, path.name)


def load_reports_map(target: Path) -> dict[str, dict[str, Any]]:
    """Load either a single model JSON, a matrix-summary.json, or a directory of per-model JSONs."""
    if target.is_dir():
        matrix_file = target / "matrix-summary.json"
        if matrix_file.is_file():
            data = json.loads(matrix_file.read_text(encoding="utf-8"))
            return {
                rep["model"]: validate_report(rep, f"{matrix_file.name}[{rep.get('model', '?')}]")
                for rep in data.get("reports") or []
            }
        out: dict[str, dict[str, Any]] = {}
        for p in sorted(target.glob("*.json")):
            if p.name == "matrix-summary.json":
                continue
            rep = read_report(p)
            if "model" in rep and "serial_summary" in rep:
                out[rep["model"]] = rep
        return out
    data = json.loads(target.read_text(encoding="utf-8"))
    if "reports" in data and isinstance(data["reports"], list):
        return {
            rep["model"]: validate_report(rep, f"{target.name}[{rep.get('model', '?')}]")
            for rep in data["reports"]
        }
    return {data["model"]: validate_report(data, target.name)}


def _secs(value: float | None) -> str:
    return f"{value:.3f} s" if value is not None else "Unmeasured"


def _speedup(left_val: float | None, right_val: float | None) -> str:
    if left_val is None or right_val is None or left_val <= 0 or right_val <= 0:
        return "—"
    ratio = right_val / left_val
    return f"{ratio:.2f}×"


def compare_pair(left: dict[str, Any], right: dict[str, Any], *, strict: bool = False) -> str:
    validate_report(left, f"left[{left.get('model', '?')}]")
    validate_report(right, f"right[{right.get('model', '?')}]")
    warnings: list[str] = []
    for key in ("suite_sha256", "model", "top_k", "ollama_think", "ollama_num_ctx"):
        if left.get(key) != right.get(key):
            msg = f"Reports differ in {key}: {left.get(key)!r} vs {right.get(key)!r}."
            if strict or key == "model":
                raise ValueError(msg)
            warnings.append(msg)
    if bool(left.get("git_dirty")) or bool(right.get("git_dirty")):
        msg = f"Dirty git tree recorded: left={bool(left.get('git_dirty'))}, right={bool(right.get('git_dirty'))}."
        if strict:
            raise ValueError(msg)
        warnings.append(msg)
    if left.get("commit") != right.get("commit"):
        msg = f"Reports differ in commit: {str(left.get('commit', ''))[:7]} vs {str(right.get('commit', ''))[:7]}."
        if strict:
            raise ValueError(msg)
        warnings.append(msg)
    if len(left.get("serial") or []) != len(right.get("serial") or []) or ("parallel" in left) != ("parallel" in right):
        msg = "Repeat count or two-client parallel setting differs."
        if strict:
            raise ValueError(msg)
        warnings.append(msg)

    left_models = left.get("models") or {}
    right_models = right.get("models") or {}
    if set(left_models) != set(right_models):
        msg = f"Model metadata keys differ: {sorted(left_models)} vs {sorted(right_models)}."
        if strict:
            raise ValueError(msg)
        warnings.append(msg)

    for tag in sorted(set(left_models) | set(right_models)):
        left_meta = left_models.get(tag, {})
        right_meta = right_models.get(tag, {})
        if left_meta.get("digest") != right_meta.get("digest"):
            msg = f"Different digests for {tag}."
            if strict:
                raise ValueError(msg)
            warnings.append(msg)
        ctxs = [observed_contexts(rep, tag) for rep in (left, right)]
        if ctxs[0] != ctxs[1]:
            msg = f"{tag} runtime context lengths differ: {sorted(ctxs[0])} vs {sorted(ctxs[1])}."
            if strict:
                raise ValueError(msg)
            warnings.append(msg)

    if left.get("ollama_version") != right.get("ollama_version"):
        warnings.append(
            f"Ollama versions differ ({left.get('ollama_version')} vs {right.get('ollama_version')})."
        )

    def cold(report: dict[str, Any]) -> str:
        if report.get("start_state") != "model_not_resident":
            return "Already resident"
        serial = report.get("serial") or []
        turns = serial[0].get("turns") or [] if serial else []
        if not turns:
            return "Unmeasured"
        row = turns[0]
        return f"{_secs(row.get('ttft_s'))} / {_secs(row.get('total_s'))}"

    def ratio(summary: dict[str, Any], num: str, den: str, fallback_den: str | None = None) -> str:
        denom = summary.get(den)
        if denom is None and fallback_den is not None:
            denom = summary.get(fallback_den)
        return f"{summary[num]}/{denom}"

    model_tag = left["model"]
    l_ser, r_ser = left["serial_summary"], right["serial_summary"]
    l_vram, l_sz, l_pct = observed_vram(left, model_tag)
    r_vram, r_sz, r_pct = observed_vram(right, model_tag)
    l_ctx = ",".join(str(c) for c in sorted(observed_contexts(left, model_tag))) or "—"
    r_ctx = ",".join(str(c) for c in sorted(observed_contexts(right, model_tag))) or "—"

    rows: list[tuple[str, str, str, str]] = [
        ("Cold first token / completion", cold(left), cold(right), "—"),
        (
            "Warm median first token (TTFT)",
            _secs(l_ser["median_warm_ttft_s"]),
            _secs(r_ser["median_warm_ttft_s"]),
            _speedup(l_ser["median_warm_ttft_s"], r_ser["median_warm_ttft_s"]),
        ),
        (
            "Warm median completion",
            _secs(l_ser["median_warm_total_s"]),
            _secs(r_ser["median_warm_total_s"]),
            _speedup(l_ser["median_warm_total_s"], r_ser["median_warm_total_s"]),
        ),
        (
            "Warm median throughput (chars/s)",
            f"{l_ser['median_warm_chars_per_s']:.1f}" if l_ser.get("median_warm_chars_per_s") is not None else "—",
            f"{r_ser['median_warm_chars_per_s']:.1f}" if r_ser.get("median_warm_chars_per_s") is not None else "—",
            "—",
        ),
        ("Answer checks passed", ratio(l_ser, "answer_passes", "planned_turns", "completed_turns"), ratio(r_ser, "answer_passes", "planned_turns", "completed_turns"), "—"),
        ("Source checks passed", ratio(l_ser, "source_passes", "planned_source_checks", "source_checks"), ratio(r_ser, "source_passes", "planned_source_checks", "source_checks"), "—"),
        ("Joint checks passed", ratio(l_ser, "joint_passes", "planned_turns", "completed_turns"), ratio(r_ser, "joint_passes", "planned_turns", "completed_turns"), "—"),
        ("GPU VRAM / Total (offload %)", f"{l_vram:.2f} / {l_sz:.2f} GB ({l_pct:.0f}%)", f"{r_vram:.2f} / {r_sz:.2f} GB ({r_pct:.0f}%)", "—"),
        ("Observed runtime context", l_ctx, r_ctx, "—"),
        (
            "Clean index build (`bge-m3`)",
            _secs(left["clean_build"]["seconds"]),
            _secs(right["clean_build"]["seconds"]),
            _speedup(left["clean_build"]["seconds"], right["clean_build"]["seconds"]),
        ),
        (
            "Incremental build (`bge-m3`)",
            _secs(left["incremental_build"]["seconds"]),
            _secs(right["incremental_build"]["seconds"]),
            _speedup(left["incremental_build"]["seconds"], right["incremental_build"]["seconds"]),
        ),
    ]
    if "parallel_summary" in left and "parallel_summary" in right:
        rows.extend(
            [
                (
                    "Two-client parallel wall time",
                    _secs(left["parallel_wall_s"]),
                    _secs(right["parallel_wall_s"]),
                    _speedup(left["parallel_wall_s"], right["parallel_wall_s"]),
                ),
                (
                    "Two-client joint checks passed",
                    ratio(left["parallel_summary"], "joint_passes", "planned_turns", "completed_turns"),
                    ratio(right["parallel_summary"], "joint_passes", "planned_turns", "completed_turns"),
                    "—",
                ),
            ]
        )

    out: list[str] = [
        f"### `{model_tag}` · commit `{str(left.get('commit', ''))[:7]}` · top-k `{left['top_k']}`",
        "",
    ]
    if warnings:
        for w in warnings:
            out.append(f"> Note: {w}")
        out.append("")
    out.append(f"| Measurement | {left['host']} | {right['host']} | Ratio ({right['host']} / {left['host']}) |")
    out.append("| --- | ---: | ---: | ---: |")
    for label, a, b, sp in rows:
        out.append(f"| {label} | {a} | {b} | {sp} |")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("left", type=Path, help="Left report JSON, matrix-summary.json, or results directory.")
    parser.add_argument("right", type=Path, help="Right report JSON, matrix-summary.json, or results directory.")
    parser.add_argument("--strict", action="store_true", help="Fail if commit, suite hash, context length, or digests differ.")
    args = parser.parse_args(argv)
    try:
        left_map = load_reports_map(args.left)
        right_map = load_reports_map(args.right)
        common = [m for m in left_map if m in right_map]
        if not common:
            raise ValueError(
                f"No overlapping models between {args.left} ({sorted(left_map)}) and {args.right} ({sorted(right_map)})."
            )
        blocks = [compare_pair(left_map[m], right_map[m], strict=args.strict) for m in common]
        print("\n\n".join(blocks))
        only_left = sorted(set(left_map) - set(right_map))
        only_right = sorted(set(right_map) - set(left_map))
        if only_left or only_right:
            print(f"\nModels only on left: {only_left}; only on right: {only_right}", file=sys.stderr)
        return 0
    except (OSError, KeyError, ValueError) as exc:
        print(f"Cannot compare reports: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
