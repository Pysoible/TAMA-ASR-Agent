#!/usr/bin/env python3
"""Build a ContextASR-Bench Mandarin entity benchmark manifest.

This downloads only the Mandarin metadata JSONL files. Audio tarballs are large,
so the manifest keeps Hugging Face audio URLs for later ASR batch inference.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any


CONTEXTASR_BASE_URL = "https://huggingface.co/datasets/MrSupW/ContextASR-Bench/resolve/main"

SUBSETS: dict[str, str] = {
    "ContextASR-Speech": "ContextASR-Speech_Mandarin.jsonl",
    "ContextASR-Dialogue": "ContextASR-Dialogue_Mandarin.jsonl",
}

DEFAULT_RAW_DIR = Path("data/contextasr_bench_mandarin/raw")
DEFAULT_OUTPUT_JSONL = Path("data/contextasr_bench_mandarin/contextasr_mandarin_manifest.jsonl")
DEFAULT_REPORT = Path("data/contextasr_bench_mandarin/contextasr_mandarin_report.json")


def audio_url(relative_path: str) -> str:
    encoded_path = urllib.parse.quote(relative_path.strip().lstrip("/"), safe="/")
    return f"{CONTEXTASR_BASE_URL}/{encoded_path}"


def metadata_url(filename: str) -> str:
    return f"{CONTEXTASR_BASE_URL}/{urllib.parse.quote(filename, safe='')}"


def normalize_contextasr_record(raw: dict[str, Any], subset: str) -> dict[str, Any]:
    entities = raw.get("entity_list") or []
    if not isinstance(entities, list):
        entities = []
    entity_list = [str(entity).strip() for entity in entities if str(entity).strip()]
    audio_path = str(raw.get("audio", "")).strip()
    return {
        "benchmark": "ContextASR-Bench",
        "subset": subset,
        "uniq_id": str(raw.get("uniq_id", "")).strip(),
        "language": str(raw.get("language", "Mandarin")).strip() or "Mandarin",
        "domain_label": str(raw.get("domain_label", "")).strip(),
        "entity_list": entity_list,
        "entity_count": len(entity_list),
        "text": str(raw.get("text", "")).strip(),
        "duration": float(raw.get("duration", 0.0) or 0.0),
        "audio_path": audio_path,
        "audio_url": audio_url(audio_path) if audio_path else "",
    }


def download_file(url: str, path: Path, overwrite: bool) -> None:
    if path.exists() and not overwrite:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=60) as response:
        path.write_bytes(response.read())


def iter_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, start=1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSONL at {path}:{line_number}") from exc
    return rows


def selected_subsets(names: list[str]) -> dict[str, str]:
    if not names:
        return SUBSETS
    unknown = sorted(set(names) - set(SUBSETS))
    if unknown:
        raise ValueError(f"Unknown subset(s): {', '.join(unknown)}")
    return {name: SUBSETS[name] for name in names}


def build_manifest(args: argparse.Namespace) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    records: list[dict[str, Any]] = []
    input_files: dict[str, str] = {}
    for subset, filename in selected_subsets(args.subset).items():
        raw_path = args.raw_dir / filename
        download_file(metadata_url(filename), raw_path, args.overwrite)
        input_files[subset] = str(raw_path)
        for raw in iter_jsonl(raw_path):
            record = normalize_contextasr_record(raw, subset)
            if not record["uniq_id"] or not record["text"] or not record["entity_list"]:
                continue
            records.append(record)
            if args.limit and len(records) >= args.limit:
                break
        if args.limit and len(records) >= args.limit:
            break

    subset_counts = Counter(record["subset"] for record in records)
    domain_counts = Counter(record["domain_label"] for record in records)
    entity_counts = Counter(entity for record in records for entity in record["entity_list"])
    duration_seconds = sum(float(record["duration"]) for record in records)
    report = {
        "metadata": {
            "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "benchmark": "ContextASR-Bench",
            "language": "Mandarin",
            "source": "https://huggingface.co/datasets/MrSupW/ContextASR-Bench",
            "record_count": len(records),
            "entity_mention_count": sum(record["entity_count"] for record in records),
            "unique_entity_count": len(entity_counts),
            "duration_hours": round(duration_seconds / 3600, 4),
            "audio_download_policy": "manifest keeps audio_url only; audio files are not downloaded by this script",
            "input_files": input_files,
        },
        "subset_counts": dict(subset_counts.most_common()),
        "domain_counts": dict(domain_counts.most_common()),
        "top_entities": dict(entity_counts.most_common(100)),
    }
    return records, report


def write_outputs(records: list[dict[str, Any]], report: dict[str, Any], args: argparse.Namespace) -> None:
    args.output_jsonl.parent.mkdir(parents=True, exist_ok=True)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with args.output_jsonl.open("w", encoding="utf-8") as sink:
        for record in records:
            sink.write(json.dumps(record, ensure_ascii=False) + "\n")
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW_DIR)
    parser.add_argument("--output-jsonl", type=Path, default=DEFAULT_OUTPUT_JSONL)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--subset", action="append", choices=sorted(SUBSETS), default=[])
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--overwrite", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    records, report = build_manifest(args)
    write_outputs(records, report, args)
    print(
        json.dumps(
            {
                "records": len(records),
                "entity_mentions": report["metadata"]["entity_mention_count"],
                "unique_entities": report["metadata"]["unique_entity_count"],
                "output_jsonl": str(args.output_jsonl),
                "report": str(args.report),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
