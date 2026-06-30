#!/usr/bin/env python3
"""Evaluate ContextASR-Bench entity recall from ASR text outputs."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any


DEFAULT_MANIFEST = Path("data/contextasr_bench_mandarin/contextasr_mandarin_speech_manifest.jsonl")
DEFAULT_OUTPUT_JSONL = Path("data/contextasr_bench_mandarin/contextasr_entity_error_samples.jsonl")
DEFAULT_REPORT = Path("data/contextasr_bench_mandarin/contextasr_entity_eval_report.json")


def normalize_text(text: str) -> str:
    chars: list[str] = []
    for ch in text:
        for normalized_ch in unicodedata.normalize("NFKC", ch).lower():
            category = unicodedata.category(normalized_ch)
            if normalized_ch.isspace() or category[0] in {"P", "Z"}:
                continue
            chars.append(normalized_ch)
    return "".join(chars)


def entity_present(text: str, entity: str) -> bool:
    return normalize_text(entity) in normalize_text(text)


def extract_entity_errors(record: dict[str, Any], asr_text: str) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    for entity in record.get("entity_list", []):
        entity_text = str(entity).strip()
        if not entity_text or entity_present(asr_text, entity_text):
            continue
        errors.append(
            {
                "uniq_id": record["uniq_id"],
                "benchmark": record.get("benchmark", "ContextASR-Bench"),
                "subset": record.get("subset", ""),
                "domain_label": record.get("domain_label", ""),
                "target_entity": entity_text,
                "target_entity_normalized": normalize_text(entity_text),
                "error_type": "entity_missing_or_corrupted",
                "asr_text": asr_text,
                "reference_text": record.get("text", ""),
                "audio_url": record.get("audio_url", ""),
            }
        )
    return errors


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, start=1):
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSONL at {path}:{line_number}") from exc
    return records


def load_asr_outputs(path: Path) -> dict[str, str]:
    outputs: dict[str, str] = {}
    for row in load_jsonl(path):
        uniq_id = str(row.get("uniq_id") or row.get("id") or "").strip()
        asr_text = str(row.get("asr_text") or row.get("hyp") or row.get("text") or "").strip()
        if uniq_id and asr_text:
            outputs[uniq_id] = asr_text
    return outputs


def evaluate(args: argparse.Namespace) -> dict[str, Any]:
    manifest = load_jsonl(args.manifest)
    asr_outputs = load_asr_outputs(args.asr_jsonl)
    errors: list[dict[str, Any]] = []
    matched_records = 0
    entity_total = 0
    entity_hit = 0
    domain_total: Counter[str] = Counter()
    domain_hit: Counter[str] = Counter()

    for record in manifest:
        uniq_id = record["uniq_id"]
        asr_text = asr_outputs.get(uniq_id)
        if asr_text is None:
            continue
        matched_records += 1
        for entity in record.get("entity_list", []):
            entity_text = str(entity).strip()
            if not entity_text:
                continue
            entity_total += 1
            domain_total[record.get("domain_label", "")] += 1
            hit = entity_present(asr_text, entity_text)
            entity_hit += int(hit)
            domain_hit[record.get("domain_label", "")] += int(hit)
        errors.extend(extract_entity_errors(record, asr_text))

    args.output_jsonl.parent.mkdir(parents=True, exist_ok=True)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with args.output_jsonl.open("w", encoding="utf-8") as sink:
        for error in errors:
            sink.write(json.dumps(error, ensure_ascii=False) + "\n")

    domain_recall = {
        domain: round(domain_hit[domain] / total, 6) if total else 0.0
        for domain, total in domain_total.most_common()
    }
    report = {
        "metadata": {
            "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "manifest": str(args.manifest),
            "asr_jsonl": str(args.asr_jsonl),
            "matched_records": matched_records,
            "manifest_records": len(manifest),
            "entity_total": entity_total,
            "entity_hit": entity_hit,
            "entity_error_count": len(errors),
            "entity_recall": round(entity_hit / entity_total, 6) if entity_total else 0.0,
        },
        "domain_entity_totals": dict(domain_total.most_common()),
        "domain_entity_hits": dict(domain_hit.most_common()),
        "domain_entity_recall": domain_recall,
        "top_missing_entities": dict(Counter(error["target_entity"] for error in errors).most_common(100)),
    }
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--asr-jsonl", type=Path, required=True)
    parser.add_argument("--output-jsonl", type=Path, default=DEFAULT_OUTPUT_JSONL)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    report = evaluate(args)
    print(json.dumps(report["metadata"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
