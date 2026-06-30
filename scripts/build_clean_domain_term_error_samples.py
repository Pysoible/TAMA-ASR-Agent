#!/usr/bin/env python3
"""Build clean domain-term ASR correction samples from aligned ASR errors.

The input is expected to be a ChineseHP/ChFT-style JSONL file where each row
contains utterance-level references, ASR hypotheses, and an `utt_errors` mapping
from ASR wrong spans to reference spans.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import difflib
import hashlib
import json
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pypinyin import lazy_pinyin


DEFAULT_INPUT = Path("/Users/panyibo/Downloads/train.jsonl")
DEFAULT_LEXICON = Path("lexicon/high_frequency_confusable_terms.json")
DEFAULT_TAXONOMY = Path("domain_subdomain_taxonomy.csv")
DEFAULT_OUTPUT_JSON = Path("data/domain_term_error_samples.clean.json")
DEFAULT_OUTPUT_JSONL = Path("data/domain_term_error_samples.clean.jsonl")
DEFAULT_REPORT = Path("data/domain_term_error_report.clean.json")

CLASSIFICATION_STANDARD = "GB/T 4754-2017 国民经济行业分类"

KNOWN_CATEGORY_PREFIXES = ("current_affairs", "real_estate")

DOMAIN_ALLOWED_CATEGORIES: dict[str, set[str]] = {
    "公共事业与政府机构": {"current_affairs", "society", "finance", "real_estate"},
    "房产": {"real_estate", "home", "finance", "current_affairs", "society"},
    "建筑": {"real_estate", "home", "current_affairs", "society", "finance", "stocks", "technology"},
    "路建": {"real_estate", "home", "current_affairs", "society", "finance", "stocks", "technology"},
    "建材": {"finance", "stocks", "real_estate", "home", "technology", "current_affairs", "society"},
    "制造行业": {"technology", "finance", "stocks", "current_affairs", "society"},
    "能源": {"finance", "stocks", "technology", "current_affairs", "society"},
    "资源与重工业": {"finance", "stocks", "technology", "current_affairs", "society"},
    "商贸与零售行业": {"finance", "stocks", "technology", "current_affairs", "society", "home"},
    "金融行业": {"finance", "stocks", "current_affairs", "society"},
}

PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}


@dataclass(frozen=True)
class TermEntry:
    term_id: str
    term: str
    normalized: str
    pinyin: str
    domain: str
    subdomain: str
    hierarchy_path: str
    confusable_terms: tuple[str, ...]
    priority: str
    asr_weight: float


def stable_id(*parts: str) -> str:
    return hashlib.sha1("\u241f".join(parts).encode("utf-8")).hexdigest()[:16]


def is_ignored_char(ch: str) -> bool:
    category = unicodedata.category(ch)
    return ch.isspace() or category[0] in {"P", "Z"}


def normalize_text(text: str) -> str:
    chars: list[str] = []
    for ch in text:
        for normalized_ch in unicodedata.normalize("NFKC", ch).lower():
            if not is_ignored_char(normalized_ch):
                chars.append(normalized_ch)
    return "".join(chars)


_PINYIN_CACHE: dict[str, str] = {}


def pinyin_key(text: str) -> str:
    normalized = normalize_text(text)
    if normalized not in _PINYIN_CACHE:
        _PINYIN_CACHE[normalized] = "".join(lazy_pinyin(normalized, errors="default")).lower()
    return _PINYIN_CACHE[normalized]


def similarity(left: str, right: str) -> float:
    if not left or not right:
        return 0.0
    return difflib.SequenceMatcher(None, left, right, autojunk=False).ratio()


def needs_ascii_boundary(term: str) -> bool:
    return any(ch.isascii() and ch.isalnum() for ch in term)


def has_valid_ascii_boundary(text: str, start: int, end: int) -> bool:
    if start > 0 and text[start - 1].isascii() and text[start - 1].isalnum():
        return False
    if end < len(text) and text[end].isascii() and text[end].isalnum():
        return False
    return True


def contains_term(text: str, term: str) -> bool:
    start = text.find(term)
    while start != -1:
        end = start + len(term)
        if not needs_ascii_boundary(term) or has_valid_ascii_boundary(text, start, end):
            return True
        start = text.find(term, start + 1)
    return False


def contains_term_in_raw_text(raw_text: str, term: str) -> bool:
    if not needs_ascii_boundary(term):
        return term in normalize_text(raw_text)
    folded = unicodedata.normalize("NFKC", raw_text).lower()
    pattern = rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])"
    return re.search(pattern, folded) is not None


def aligned_wrong_span(correct_norm: str, wrong_norm: str, start: int, end: int) -> str:
    matcher = difflib.SequenceMatcher(None, correct_norm, wrong_norm, autojunk=False)
    spans: list[tuple[int, int]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "insert":
            if start <= i1 <= end:
                spans.append((j1, j2))
            continue
        if i2 <= start:
            continue
        if i1 >= end:
            break

        overlap_start = max(i1, start)
        overlap_end = min(i2, end)
        if overlap_start >= overlap_end:
            continue

        if tag == "equal":
            spans.append((j1 + overlap_start - i1, j1 + overlap_end - i1))
        elif tag == "replace":
            correct_len = i2 - i1
            wrong_len = j2 - j1
            if correct_len == wrong_len:
                spans.append((j1 + overlap_start - i1, j1 + overlap_end - i1))
            elif correct_len > 0:
                wrong_start = j1 + round((overlap_start - i1) * wrong_len / correct_len)
                wrong_end = j1 + round((overlap_end - i1) * wrong_len / correct_len)
                spans.append((wrong_start, max(wrong_start + 1, wrong_end)))

    non_empty_spans = [(span_start, span_end) for span_start, span_end in spans if span_start != span_end]
    if not non_empty_spans:
        return ""
    return wrong_norm[
        min(span[0] for span in non_empty_spans) : max(span[1] for span in non_empty_spans)
    ]


def source_category(source_key: str) -> str:
    for prefix in KNOWN_CATEGORY_PREFIXES:
        if source_key.startswith(f"{prefix}_"):
            return prefix
    return source_key.split("_", 1)[0] if source_key else ""


def category_allowed(domain: str, category: str) -> bool:
    return category in DOMAIN_ALLOWED_CATEGORIES.get(domain, set())


def load_taxonomy_pairs(path: Path) -> set[tuple[str, str]]:
    with path.open(encoding="utf-8") as f:
        return {(row["domain"], row["subdomain"]) for row in csv.DictReader(f)}


def better_term(left: TermEntry, right: TermEntry) -> TermEntry:
    left_key = (PRIORITY_RANK.get(left.priority, 9), -left.asr_weight, -len(left.normalized))
    right_key = (PRIORITY_RANK.get(right.priority, 9), -right.asr_weight, -len(right.normalized))
    return left if left_key <= right_key else right


def load_terms(path: Path, min_term_len: int, max_term_len: int) -> dict[str, TermEntry]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    terms: dict[str, TermEntry] = {}
    for item in payload.get("terms", []):
        normalized = normalize_text(str(item.get("term", "")))
        if not (min_term_len <= len(normalized) <= max_term_len):
            continue
        entry = TermEntry(
            term_id=str(item["term_id"]),
            term=str(item["term"]),
            normalized=normalized,
            pinyin=pinyin_key(normalized),
            domain=str(item.get("domain", "")),
            subdomain=str(item.get("subdomain", "")),
            hierarchy_path=str(item.get("hierarchy_path", "")),
            confusable_terms=tuple(str(term) for term in item.get("confusable_terms", [])),
            priority=str(item.get("priority", "medium")),
            asr_weight=float(item.get("asr_weight", 0.8)),
        )
        if normalized in terms:
            terms[normalized] = better_term(terms[normalized], entry)
        else:
            terms[normalized] = entry
    return terms


def classify_error(entry: TermEntry, wrong_span: str, hyp_norm: str, pinyin_sim: float) -> str:
    confusable_norms = [normalize_text(item) for item in entry.confusable_terms]
    if any(item and item in hyp_norm for item in confusable_norms):
        return "known_confusable"
    if pinyin_sim >= 0.58:
        return "phonetic_substitution"
    return "missing_or_substitution"


def is_valid_candidate(
    entry: TermEntry,
    target_norm: str,
    wrong_span: str,
    asr_text: str,
    hyp_norm: str,
    args: argparse.Namespace,
) -> tuple[bool, str, float, float, bool]:
    if not wrong_span:
        return False, "empty_wrong_span", 0.0, 0.0, False
    if wrong_span == target_norm:
        return False, "wrong_same_as_target", 0.0, 0.0, False
    if contains_term_in_raw_text(asr_text, target_norm):
        return False, "target_in_hyp", 0.0, 0.0, False
    if len(wrong_span) > max(args.max_wrong_span_len, len(target_norm) * args.max_wrong_span_ratio):
        return False, "long_wrong_span", 0.0, 0.0, False

    confusable_norms = [normalize_text(item) for item in entry.confusable_terms]
    known_confusable = any(item and item in hyp_norm for item in confusable_norms)
    pinyin_sim = similarity(pinyin_key(wrong_span), entry.pinyin)
    char_sim = similarity(wrong_span, target_norm)
    if not (
        known_confusable
        or pinyin_sim >= args.min_wrong_pinyin_similarity
        or char_sim >= args.min_wrong_char_similarity
    ):
        return False, "low_similarity", pinyin_sim, char_sim, known_confusable
    return True, "", pinyin_sim, char_sim, known_confusable


def find_target_in_correct_span(
    correct_norm: str,
    asr_text: str,
    category: str,
    terms_by_norm: dict[str, TermEntry],
    term_lengths: list[int],
    drop_counts: Counter[str],
) -> tuple[str, TermEntry, int, int] | None:
    for length in term_lengths:
        if length > len(correct_norm):
            continue
        for start in range(0, len(correct_norm) - length + 1):
            target_norm = correct_norm[start : start + length]
            entry = terms_by_norm.get(target_norm)
            if not entry:
                continue
            if not category_allowed(entry.domain, category):
                drop_counts["category_mismatch"] += 1
                continue
            if needs_ascii_boundary(target_norm) and not has_valid_ascii_boundary(
                correct_norm, start, start + length
            ):
                drop_counts["ascii_boundary"] += 1
                continue
            if contains_term_in_raw_text(asr_text, target_norm):
                drop_counts["target_in_hyp"] += 1
                continue
            return target_norm, entry, start, start + length
    return None


def iter_samples(args: argparse.Namespace) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    terms_by_norm = load_terms(args.lexicon, args.min_term_len, args.max_term_len)
    term_lengths = sorted({len(term) for term in terms_by_norm}, reverse=True)
    taxonomy_pairs = load_taxonomy_pairs(args.taxonomy)

    row_count = 0
    utt_count = 0
    error_pair_count = 0
    drop_counts: Counter[str] = Counter()
    category_counts: Counter[str] = Counter()
    seen: set[tuple[str, str, str]] = set()
    samples: list[dict[str, Any]] = []

    with args.input.open(encoding="utf-8") as source:
        for line in source:
            row_count += 1
            if args.limit_rows and row_count > args.limit_rows:
                break
            obj = json.loads(line)
            source_key = str(obj.get("key", ""))
            category = source_category(source_key)
            category_counts[category] += 1

            for utt_index, utt in enumerate(obj.get("utts") or []):
                utt_count += 1
                reference_text = str(utt.get("utt_ref", "")).strip()
                asr_text = str(utt.get("utt_hyp", "")).strip()
                if not reference_text or not asr_text:
                    drop_counts["empty_ref_or_hyp"] += 1
                    continue
                hyp_norm = normalize_text(asr_text)
                segment_key = str(utt.get("utt_key") or f"{source_key}_{utt_index:04d}")
                for wrong_text, correct_text in (utt.get("utt_errors") or {}).items():
                    error_pair_count += 1
                    correct_norm = normalize_text(str(correct_text))
                    wrong_norm = normalize_text(str(wrong_text))
                    if not correct_norm or not wrong_norm:
                        drop_counts["empty_error_pair"] += 1
                        continue

                    target = find_target_in_correct_span(
                        correct_norm,
                        asr_text,
                        category,
                        terms_by_norm,
                        term_lengths,
                        drop_counts,
                    )
                    if not target:
                        continue
                    target_norm, entry, start, end = target
                    if (entry.domain, entry.subdomain) not in taxonomy_pairs:
                        drop_counts["invalid_taxonomy_pair"] += 1
                        continue

                    wrong_span = aligned_wrong_span(correct_norm, wrong_norm, start, end) or wrong_norm
                    valid, reason, pinyin_sim, _char_sim, _known = is_valid_candidate(
                        entry,
                        target_norm,
                        wrong_span,
                        asr_text,
                        hyp_norm,
                        args,
                    )
                    if not valid:
                        drop_counts[reason] += 1
                        continue

                    dedup_key = (segment_key, entry.term_id, wrong_span)
                    if dedup_key in seen:
                        drop_counts["duplicate"] += 1
                        continue
                    seen.add(dedup_key)

                    sample = {
                        "id": stable_id(segment_key, entry.term_id, str(start), wrong_span, reference_text, asr_text),
                        "source_key": source_key,
                        "segment_key": segment_key,
                        "domain": entry.domain,
                        "subdomain": entry.subdomain,
                        "hierarchy_path": entry.hierarchy_path,
                        "target_term": entry.term,
                        "target_term_normalized": entry.normalized,
                        "wrong_span_normalized": wrong_span,
                        "error_type": classify_error(entry, wrong_span, hyp_norm, pinyin_sim),
                        "asr_text": asr_text,
                        "reference_text": reference_text,
                        "split": args.split,
                    }
                    samples.append(sample)
                    if args.max_samples and len(samples) >= args.max_samples:
                        break
                if args.max_samples and len(samples) >= args.max_samples:
                    break
            if args.max_samples and len(samples) >= args.max_samples:
                break

    stats = {
        "row_count": row_count,
        "utterance_count": utt_count,
        "error_pair_count": error_pair_count,
        "drop_counts": dict(drop_counts.most_common()),
        "category_counts": dict(category_counts.most_common()),
    }
    return samples, stats


def write_outputs(samples: list[dict[str, Any]], stats: dict[str, Any], args: argparse.Namespace) -> None:
    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    args.output_jsonl.parent.mkdir(parents=True, exist_ok=True)
    args.report.parent.mkdir(parents=True, exist_ok=True)

    domain_counts = Counter(sample["domain"] for sample in samples)
    subdomain_counts = Counter(f"{sample['domain']} > {sample['subdomain']}" for sample in samples)
    term_counts = Counter(
        f"{sample['domain']} > {sample['subdomain']} > {sample['target_term']}" for sample in samples
    )
    error_type_counts = Counter(sample["error_type"] for sample in samples)

    metadata = {
        "sample_count": len(samples),
        "format": "clean_domain_term_asr_error_samples",
        "description": "Clean text-only ASR domain-term correction samples extracted from aligned ASR error spans.",
        "classification_standard": CLASSIFICATION_STANDARD,
        "classification_level": "domain=业务范围, subdomain=GB/T 4754 类目名称",
        "extraction_method": "utt_errors_gold_alignment",
        "cleaning_rules": [
            "The reference-side aligned error span must contain a current lexicon domain term.",
            "The ASR hypothesis must not already contain the target term; ASCII terms require token boundaries.",
            "The wrong span must be local, non-empty, and different from the target term.",
            "The source category must be compatible with the target domain to reduce accidental cross-domain matches.",
            "Known confusable terms, pinyin similarity, or character similarity must support the correction pair.",
        ],
        "domain_counts": dict(domain_counts.most_common()),
        "subdomain_counts": dict(subdomain_counts.most_common()),
        "error_type_counts": dict(error_type_counts.most_common()),
        "top_target_terms": dict(term_counts.most_common()),
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    payload = {"metadata": metadata, "samples": samples}
    args.output_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    with args.output_jsonl.open("w", encoding="utf-8") as sink:
        for sample in samples:
            sink.write(json.dumps(sample, ensure_ascii=False) + "\n")

    report = {
        "metadata": {
            "generated_at": metadata["generated_at"],
            "input": str(args.input),
            "lexicon": str(args.lexicon),
            "taxonomy": str(args.taxonomy),
            "output_json": str(args.output_json),
            "output_jsonl": str(args.output_jsonl),
            "sample_count": len(samples),
            "min_term_len": args.min_term_len,
            "max_term_len": args.max_term_len,
            "max_wrong_span_len": args.max_wrong_span_len,
            "max_wrong_span_ratio": args.max_wrong_span_ratio,
            "min_wrong_pinyin_similarity": args.min_wrong_pinyin_similarity,
            "min_wrong_char_similarity": args.min_wrong_char_similarity,
        },
        **stats,
        "domain_counts": dict(domain_counts.most_common()),
        "subdomain_counts": dict(subdomain_counts.most_common()),
        "term_counts": dict(term_counts.most_common()),
        "error_type_counts": dict(error_type_counts.most_common()),
    }
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--lexicon", type=Path, default=DEFAULT_LEXICON)
    parser.add_argument("--taxonomy", type=Path, default=DEFAULT_TAXONOMY)
    parser.add_argument("--output-json", type=Path, default=DEFAULT_OUTPUT_JSON)
    parser.add_argument("--output-jsonl", type=Path, default=DEFAULT_OUTPUT_JSONL)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--split", default="train")
    parser.add_argument("--limit-rows", type=int, default=0)
    parser.add_argument("--max-samples", type=int, default=0)
    parser.add_argument("--min-term-len", type=int, default=2)
    parser.add_argument("--max-term-len", type=int, default=10)
    parser.add_argument("--max-wrong-span-len", type=int, default=8)
    parser.add_argument("--max-wrong-span-ratio", type=int, default=3)
    parser.add_argument("--min-wrong-pinyin-similarity", type=float, default=0.58)
    parser.add_argument("--min-wrong-char-similarity", type=float, default=0.35)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    samples, stats = iter_samples(args)
    write_outputs(samples, stats, args)
    print(
        json.dumps(
            {
                "samples": len(samples),
                "output_json": str(args.output_json),
                "output_jsonl": str(args.output_jsonl),
                "report": str(args.report),
                "drop_counts": stats["drop_counts"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
