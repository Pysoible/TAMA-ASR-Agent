#!/usr/bin/env python3
"""Extract domain lexicon ASR error samples from ContextASR-Bench Mandarin.

The script has two modes:
- candidate-only mode: no ASR JSONL is provided; it outputs ContextASR records
  whose reference text or entity list contains terms from the project lexicon.
- error mode: an ASR JSONL is provided; it outputs actual lexicon term errors
  where the target term appears in the reference but is absent from ASR text.
"""

from __future__ import annotations

import argparse
import datetime as dt
import difflib
import json
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any


DEFAULT_MANIFEST = Path("data/contextasr_bench_mandarin/contextasr_mandarin_speech_manifest.jsonl")
DEFAULT_LEXICON = Path("lexicon/high_frequency_confusable_terms.json")
DEFAULT_CANDIDATE_OUTPUT = Path("data/contextasr_bench_mandarin/contextasr_domain_lexicon_candidate_samples.json")
DEFAULT_ERROR_OUTPUT = Path("data/contextasr_bench_mandarin/contextasr_domain_lexicon_error_samples.json")
DEFAULT_REPORT = Path("data/contextasr_bench_mandarin/contextasr_domain_lexicon_error_report.json")


def normalize_text(text: str) -> str:
    chars: list[str] = []
    for ch in str(text):
        for normalized_ch in unicodedata.normalize("NFKC", ch).lower():
            category = unicodedata.category(normalized_ch)
            if normalized_ch.isspace() or category[0] in {"P", "Z"}:
                continue
            chars.append(normalized_ch)
    return "".join(chars)


def normalize_with_map(text: str) -> tuple[str, list[int]]:
    chars: list[str] = []
    index_map: list[int] = []
    for original_index, ch in enumerate(str(text)):
        for normalized_ch in unicodedata.normalize("NFKC", ch).lower():
            category = unicodedata.category(normalized_ch)
            if normalized_ch.isspace() or category[0] in {"P", "Z"}:
                continue
            chars.append(normalized_ch)
            index_map.append(original_index)
    return "".join(chars), index_map


def text_from_normalized_span(text: str, index_map: list[int], start: int, end: int) -> str:
    if start < 0 or end <= start or start >= len(index_map):
        return ""
    bounded_end = min(end, len(index_map))
    original_start = index_map[start]
    original_end = index_map[bounded_end - 1] + 1
    return text[original_start:original_end]


def load_jsonl(path: Path) -> list[dict[str, Any]]:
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


def load_asr_outputs(path: Path) -> dict[str, str]:
    outputs: dict[str, str] = {}
    for row in load_jsonl(path):
        uniq_id = str(row.get("uniq_id") or row.get("id") or "").strip()
        asr_text = str(row.get("asr_text") or row.get("hyp") or row.get("prediction") or row.get("text") or "").strip()
        if uniq_id and asr_text:
            outputs[uniq_id] = asr_text
    return outputs


def load_lexicon(path: Path, min_term_len: int) -> list[dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    raw_terms = payload.get("terms", payload if isinstance(payload, list) else [])
    terms: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in raw_terms:
        term = str(raw.get("term", "")).strip()
        normalized = normalize_text(term)
        if len(normalized) < min_term_len or normalized in seen:
            continue
        seen.add(normalized)
        item = dict(raw)
        item["normalized"] = normalized
        item["confusable_terms_normalized"] = [
            normalize_text(confusable)
            for confusable in item.get("confusable_terms", [])
            if normalize_text(confusable)
        ]
        terms.append(item)
    return terms


def term_match_source(record: dict[str, Any], normalized_term: str) -> str:
    for entity in record.get("entity_list", []):
        if normalized_term in normalize_text(str(entity)):
            return "entity_list"
    if normalized_term in normalize_text(record.get("text", "")):
        return "reference_text"
    return ""


def find_candidate_hits(
    record: dict[str, Any],
    terms: list[dict[str, Any]],
    max_hits_per_record: int,
) -> list[dict[str, Any]]:
    reference_blob = f"{record.get('text', '')} {' '.join(record.get('entity_list', []))}"
    normalized_reference = normalize_text(reference_blob)
    hits: list[dict[str, Any]] = []
    for term in terms:
        normalized_term = term["normalized"]
        if normalized_term not in normalized_reference:
            continue
        source = term_match_source(record, normalized_term)
        if not source:
            continue
        hits.append(
            {
                "term": term["term"],
                "term_normalized": normalized_term,
                "domain": term.get("domain", ""),
                "subdomain": term.get("subdomain", ""),
                "hierarchy_path": term.get("hierarchy_path", ""),
                "confusable_terms": term.get("confusable_terms", []),
                "match_source": source,
            }
        )
        if max_hits_per_record and len(hits) >= max_hits_per_record:
            break
    return hits


def candidate_record(record: dict[str, Any], hit: dict[str, Any]) -> dict[str, Any]:
    return {
        "uniq_id": record.get("uniq_id", ""),
        "benchmark": record.get("benchmark", "ContextASR-Bench"),
        "subset": record.get("subset", ""),
        "contextasr_domain_label": record.get("domain_label", ""),
        "target_term": hit["term"],
        "target_term_normalized": hit["term_normalized"],
        "lexicon_domain": hit["domain"],
        "lexicon_subdomain": hit["subdomain"],
        "hierarchy_path": hit["hierarchy_path"],
        "match_source": hit["match_source"],
        "confusable_terms": hit["confusable_terms"],
        "reference_text": record.get("text", ""),
        "entity_list": record.get("entity_list", []),
        "audio_url": record.get("audio_url", ""),
        "is_actual_asr_error": False,
        "note": "Candidate only: run Qwen3-Omni and provide asr_text before labeling this as an ASR recognition error.",
    }


def wrong_span_from_confusables(asr_text: str, confusable_terms: list[str]) -> tuple[str, str]:
    asr_norm, asr_map = normalize_with_map(asr_text)
    for confusable in confusable_terms:
        confusable_norm = normalize_text(confusable)
        if not confusable_norm:
            continue
        start = asr_norm.find(confusable_norm)
        if start >= 0:
            end = start + len(confusable_norm)
            return text_from_normalized_span(asr_text, asr_map, start, end), confusable_norm
    return "", ""


def wrong_span_by_alignment(reference_text: str, asr_text: str, target_normalized: str) -> tuple[str, str, str]:
    ref_norm, _ = normalize_with_map(reference_text)
    asr_norm, asr_map = normalize_with_map(asr_text)
    target_start = ref_norm.find(target_normalized)
    if target_start < 0:
        return "", "", "no_target_in_reference"
    target_end = target_start + len(target_normalized)

    matcher = difflib.SequenceMatcher(None, ref_norm, asr_norm, autojunk=False)
    asr_spans: list[tuple[int, int]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal" or i2 <= target_start or i1 >= target_end:
            continue
        asr_spans.append((j1, j2))

    if not asr_spans:
        return "", "", "target_missing_without_aligned_span"
    asr_start = min(start for start, _ in asr_spans)
    asr_end = max(end for _, end in asr_spans)
    wrong_span = text_from_normalized_span(asr_text, asr_map, asr_start, asr_end)
    wrong_norm = asr_norm[asr_start:asr_end]
    if len(wrong_norm) > max(len(target_normalized) * 2 + 4, 12):
        return wrong_span, wrong_norm, "low_confidence_long_aligned_span"
    return wrong_span, wrong_norm, "aligned_span"


def build_error_record(record: dict[str, Any], hit: dict[str, Any], asr_text: str) -> dict[str, Any] | None:
    target_normalized = hit["term_normalized"]
    if target_normalized in normalize_text(asr_text):
        return None

    wrong_span, wrong_span_normalized = wrong_span_from_confusables(asr_text, hit.get("confusable_terms", []))
    alignment_method = "known_confusable" if wrong_span else ""
    if not wrong_span:
        wrong_span, wrong_span_normalized, alignment_method = wrong_span_by_alignment(
            record.get("text", ""),
            asr_text,
            target_normalized,
        )

    return {
        "uniq_id": record.get("uniq_id", ""),
        "benchmark": record.get("benchmark", "ContextASR-Bench"),
        "subset": record.get("subset", ""),
        "contextasr_domain_label": record.get("domain_label", ""),
        "target_term": hit["term"],
        "target_term_normalized": target_normalized,
        "wrong_span": wrong_span,
        "wrong_span_normalized": wrong_span_normalized,
        "wrong_span_alignment": alignment_method,
        "lexicon_domain": hit["domain"],
        "lexicon_subdomain": hit["subdomain"],
        "hierarchy_path": hit["hierarchy_path"],
        "match_source": hit["match_source"],
        "error_type": "domain_lexicon_term_missing_or_corrupted",
        "asr_text": asr_text,
        "reference_text": record.get("text", ""),
        "entity_list": record.get("entity_list", []),
        "audio_url": record.get("audio_url", ""),
        "is_actual_asr_error": True,
    }


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def extract(args: argparse.Namespace) -> dict[str, Any]:
    records = load_jsonl(args.manifest)
    terms = load_lexicon(args.lexicon, args.min_term_len)
    asr_outputs = load_asr_outputs(args.asr_jsonl) if args.asr_jsonl else {}

    candidates: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    matched_records = 0
    records_with_asr = 0

    for record in records:
        hits = find_candidate_hits(record, terms, args.max_hits_per_record)
        if not hits:
            continue
        matched_records += 1
        for hit in hits:
            candidates.append(candidate_record(record, hit))
            asr_text = asr_outputs.get(str(record.get("uniq_id", "")))
            if not asr_text:
                continue
            records_with_asr += 1
            error = build_error_record(record, hit, asr_text)
            if error:
                errors.append(error)

    if args.limit_candidates:
        candidates_to_write = candidates[: args.limit_candidates]
    else:
        candidates_to_write = candidates

    write_json(args.candidate_output, candidates_to_write)
    if args.asr_jsonl:
        write_json(args.error_output, errors)

    report = {
        "metadata": {
            "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "manifest": str(args.manifest),
            "lexicon": str(args.lexicon),
            "asr_jsonl": str(args.asr_jsonl) if args.asr_jsonl else "",
            "mode": "actual_error_extraction" if args.asr_jsonl else "candidate_only",
            "manifest_records": len(records),
            "lexicon_terms": len(terms),
            "matched_contextasr_records": matched_records,
            "candidate_count": len(candidates),
            "written_candidate_count": len(candidates_to_write),
            "records_with_asr": records_with_asr,
            "actual_error_count": len(errors),
        },
        "candidate_lexicon_domain_counts": dict(Counter(item["lexicon_domain"] for item in candidates).most_common()),
        "candidate_contextasr_domain_counts": dict(
            Counter(item["contextasr_domain_label"] for item in candidates).most_common(50)
        ),
        "error_lexicon_domain_counts": dict(Counter(item["lexicon_domain"] for item in errors).most_common()),
        "top_error_terms": dict(Counter(item["target_term"] for item in errors).most_common(100)),
    }
    write_json(args.report, report)
    return report


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--lexicon", type=Path, default=DEFAULT_LEXICON)
    parser.add_argument("--asr-jsonl", type=Path)
    parser.add_argument("--candidate-output", type=Path, default=DEFAULT_CANDIDATE_OUTPUT)
    parser.add_argument("--error-output", type=Path, default=DEFAULT_ERROR_OUTPUT)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--limit-candidates", type=int, default=0)
    parser.add_argument("--max-hits-per-record", type=int, default=5)
    parser.add_argument("--min-term-len", type=int, default=2)
    return parser.parse_args()


def main() -> None:
    report = extract(parse_args())
    print(json.dumps(report["metadata"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
