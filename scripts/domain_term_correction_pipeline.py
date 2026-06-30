#!/usr/bin/env python3
"""Build and evaluate a lexicon-driven ASR domain-term corrector.

The pipeline is intentionally conservative:

1. Build a correction index from the high-frequency domain lexicon.
2. Extract text-only ASR error samples where a domain term appears in `ref`
   but is missing or corrupted in `hyp`.
3. Run a baseline corrector that only performs local domain-term replacement.
"""

from __future__ import annotations

import argparse
import datetime as dt
import difflib
import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from pypinyin import lazy_pinyin


DEFAULT_LEXICON = Path("high_frequency_confusable_terms.json")
DEFAULT_INDEX = Path("lexicon/domain_correction_index.json")
DEFAULT_ERROR_SAMPLES = Path("data/domain_term_error_samples.jsonl")
DEFAULT_EXTRACTION_REPORT = Path("data/domain_term_error_report.json")
DEFAULT_PREDICTIONS = Path("data/domain_correction_predictions.jsonl")
DEFAULT_EVAL_REPORT = Path("data/domain_correction_eval.json")


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def stable_id(*parts: str) -> str:
    joined = "\u241f".join(parts)
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()[:16]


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


def normalize_with_map(text: str) -> tuple[str, list[int]]:
    chars: list[str] = []
    index_map: list[int] = []
    for original_index, ch in enumerate(text):
        for normalized_ch in unicodedata.normalize("NFKC", ch).lower():
            if not is_ignored_char(normalized_ch):
                chars.append(normalized_ch)
                index_map.append(original_index)
    return "".join(chars), index_map


_PINYIN_CACHE: dict[str, str] = {}


def pinyin_key(text: str) -> str:
    text = normalize_text(text)
    if text not in _PINYIN_CACHE:
        _PINYIN_CACHE[text] = "".join(lazy_pinyin(text, errors="default")).lower()
    return _PINYIN_CACHE[text]


def similarity(left: str, right: str) -> float:
    if not left or not right:
        return 0.0
    return difflib.SequenceMatcher(None, left, right, autojunk=False).ratio()


def edit_distance(left: str, right: str) -> int:
    if left == right:
        return 0
    if not left:
        return len(right)
    if not right:
        return len(left)
    prev = list(range(len(right) + 1))
    for i, ch_left in enumerate(left, start=1):
        curr = [i]
        for j, ch_right in enumerate(right, start=1):
            curr.append(
                min(
                    prev[j] + 1,
                    curr[j - 1] + 1,
                    prev[j - 1] + (ch_left != ch_right),
                )
            )
        prev = curr
    return prev[-1]


def cer(hypothesis: str, reference: str) -> float:
    ref_norm = normalize_text(reference)
    hyp_norm = normalize_text(hypothesis)
    if not ref_norm:
        return 0.0 if not hyp_norm else 1.0
    return edit_distance(hyp_norm, ref_norm) / len(ref_norm)


@dataclass(frozen=True)
class TermEntry:
    term_id: str
    term: str
    normalized: str
    pinyin: str
    domain: str
    subdomain: str
    hierarchy_path: str
    aliases: tuple[str, ...]
    confusable_terms: tuple[str, ...]
    priority: str
    asr_weight: float

    def as_candidate(self, reason: str, score: float) -> dict[str, Any]:
        return {
            "term_id": self.term_id,
            "term": self.term,
            "domain": self.domain,
            "subdomain": self.subdomain,
            "hierarchy_path": self.hierarchy_path,
            "score": round(score, 4),
            "reason": reason,
        }


def load_raw_terms(path: Path) -> list[dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, list):
        return payload
    terms = payload.get("terms")
    if not isinstance(terms, list):
        raise ValueError(f"{path} does not contain a list or a top-level `terms` list")
    return terms


def load_term_entries(path: Path, min_term_len: int, max_term_len: int) -> list[TermEntry]:
    entries: list[TermEntry] = []
    seen: set[tuple[str, str, str]] = set()

    for item in load_raw_terms(path):
        term = str(item.get("term", "")).strip()
        normalized = normalize_text(term)
        if not normalized or not (min_term_len <= len(normalized) <= max_term_len):
            continue

        domain = str(item.get("domain", "")).strip()
        subdomain = str(item.get("subdomain", "")).strip()
        key = (normalized, domain, subdomain)
        if key in seen:
            continue
        seen.add(key)

        aliases = tuple(str(x).strip() for x in item.get("aliases", []) if str(x).strip())
        confusable_terms = tuple(
            str(x).strip() for x in item.get("confusable_terms", []) if str(x).strip()
        )
        term_id = str(item.get("term_id") or stable_id(term, domain, subdomain))
        entries.append(
            TermEntry(
                term_id=term_id,
                term=term,
                normalized=normalized,
                pinyin=pinyin_key(term),
                domain=domain,
                subdomain=subdomain,
                hierarchy_path=str(item.get("hierarchy_path") or f"{domain} > {subdomain}"),
                aliases=aliases,
                confusable_terms=confusable_terms,
                priority=str(item.get("priority", "medium")),
                asr_weight=float(item.get("asr_weight", 0.8)),
            )
        )

    entries.sort(key=lambda item: (item.domain, item.subdomain, -len(item.normalized), item.term))
    return entries


def build_index(args: argparse.Namespace) -> None:
    lexicon_path = Path(args.lexicon)
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    entries = load_term_entries(lexicon_path, args.min_term_len, args.max_term_len)
    confusable_index: dict[str, list[dict[str, Any]]] = defaultdict(list)
    pinyin_index: dict[str, list[str]] = defaultdict(list)
    domain_counts = Counter()

    serialized_terms: list[dict[str, Any]] = []
    for entry in entries:
        domain_counts[entry.domain] += 1
        pinyin_index[entry.pinyin].append(entry.term_id)
        serialized_terms.append(
            {
                "term_id": entry.term_id,
                "term": entry.term,
                "normalized": entry.normalized,
                "pinyin": entry.pinyin,
                "domain": entry.domain,
                "subdomain": entry.subdomain,
                "hierarchy_path": entry.hierarchy_path,
                "aliases": list(entry.aliases),
                "confusable_terms": list(entry.confusable_terms),
                "priority": entry.priority,
                "asr_weight": entry.asr_weight,
            }
        )

        for wrong in entry.confusable_terms:
            wrong_norm = normalize_text(wrong)
            if not wrong_norm or wrong_norm == entry.normalized:
                continue
            confusable_index[wrong_norm].append(entry.as_candidate("known_confusable", 0.96))

    payload = {
        "metadata": {
            "generated_at": now_iso(),
            "source_lexicon": str(lexicon_path),
            "term_count": len(serialized_terms),
            "confusable_key_count": len(confusable_index),
            "pinyin_key_count": len(pinyin_index),
            "min_term_len": args.min_term_len,
            "max_term_len": args.max_term_len,
        },
        "domain_counts": dict(domain_counts.most_common()),
        "terms": serialized_terms,
        "confusable_index": confusable_index,
        "pinyin_index": pinyin_index,
    }
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload["metadata"], ensure_ascii=False, indent=2))


def load_index(path: Path) -> tuple[list[TermEntry], dict[str, list[dict[str, Any]]]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    terms: list[TermEntry] = []
    for item in payload.get("terms", []):
        terms.append(
            TermEntry(
                term_id=item["term_id"],
                term=item["term"],
                normalized=item["normalized"],
                pinyin=item["pinyin"],
                domain=item.get("domain", ""),
                subdomain=item.get("subdomain", ""),
                hierarchy_path=item.get("hierarchy_path", ""),
                aliases=tuple(item.get("aliases", [])),
                confusable_terms=tuple(item.get("confusable_terms", [])),
                priority=item.get("priority", "medium"),
                asr_weight=float(item.get("asr_weight", 0.8)),
            )
        )
    return terms, payload.get("confusable_index", {})


def iter_segments(obj: dict[str, Any], use_utts: bool) -> Iterable[dict[str, str]]:
    key = str(obj.get("key", ""))
    if use_utts and isinstance(obj.get("utts"), list):
        for index, utt in enumerate(obj["utts"]):
            ref = str(utt.get("utt_ref", "")).strip()
            hyp = str(utt.get("utt_hyp", "")).strip()
            if ref and hyp:
                yield {
                    "source_key": key,
                    "segment_key": str(utt.get("utt_key") or f"{key}_{index:04d}"),
                    "reference_text": ref,
                    "asr_text": hyp,
                }
        return

    ref = str(obj.get("ref", "")).strip()
    hyp = str(obj.get("hyp", "")).strip()
    if ref and hyp:
        yield {
            "source_key": key,
            "segment_key": key,
            "reference_text": ref,
            "asr_text": hyp,
        }


def needs_ascii_boundary(term: str) -> bool:
    return any(ch.isascii() and ch.isalnum() for ch in term)


def has_valid_ascii_boundary(text: str, start: int, end: int) -> bool:
    if start > 0 and text[start - 1].isascii() and text[start - 1].isalnum():
        return False
    if end < len(text) and text[end].isascii() and text[end].isalnum():
        return False
    return True


def build_target_pattern(entries: list[TermEntry], include_aliases: bool) -> tuple[re.Pattern[str], dict[str, TermEntry]]:
    target_map: dict[str, TermEntry] = {}
    for entry in entries:
        target_map.setdefault(entry.normalized, entry)
        if include_aliases:
            for alias in entry.aliases:
                alias_norm = normalize_text(alias)
                if alias_norm:
                    target_map.setdefault(alias_norm, entry)

    pattern_parts: list[str] = []
    for term in sorted(target_map, key=len, reverse=True):
        escaped = re.escape(term)
        if needs_ascii_boundary(term):
            pattern_parts.append(f"(?<![a-z0-9]){escaped}(?![a-z0-9])")
        else:
            pattern_parts.append(escaped)
    pattern_text = "|".join(pattern_parts)
    if not pattern_text:
        raise ValueError("No valid domain terms were loaded for extraction")
    return re.compile(pattern_text), target_map


def aligned_hyp_span(ref_norm: str, hyp_norm: str, ref_start: int, ref_end: int) -> str:
    matcher = difflib.SequenceMatcher(None, ref_norm, hyp_norm, autojunk=False)
    spans: list[tuple[int, int]] = []
    for _tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if i2 <= ref_start:
            continue
        if i1 >= ref_end:
            break
        if j1 != j2:
            spans.append((j1, j2))
    if not spans:
        return ""
    start = min(span[0] for span in spans)
    end = max(span[1] for span in spans)
    return hyp_norm[start:end]


def excerpt(text: str, center_start: int, center_end: int, radius: int = 48) -> str:
    return text[max(0, center_start - radius) : min(len(text), center_end + radius)]


def classify_error(entry: TermEntry, wrong_span: str, hyp_norm: str) -> str:
    confusable_norms = [normalize_text(item) for item in entry.confusable_terms]
    if any(item and item in hyp_norm for item in confusable_norms):
        return "known_confusable"
    if wrong_span and similarity(pinyin_key(wrong_span), entry.pinyin) >= 0.72:
        return "phonetic_substitution"
    return "missing_or_substitution"


def known_confusable_span(entry: TermEntry, hyp_norm: str) -> str:
    confusable_norms = sorted(
        {normalize_text(item) for item in entry.confusable_terms if normalize_text(item)},
        key=len,
        reverse=True,
    )
    for item in confusable_norms:
        if item in hyp_norm:
            return item
    return ""


def is_clean_error_sample(entry: TermEntry, wrong_span: str, hyp_norm: str, args: argparse.Namespace) -> bool:
    if entry.normalized in hyp_norm:
        return False
    if needs_ascii_boundary(entry.normalized):
        for match in re.finditer(re.escape(entry.normalized), hyp_norm):
            if has_valid_ascii_boundary(hyp_norm, match.start(), match.end()):
                return False

    if not wrong_span:
        return args.keep_empty_wrong_span

    max_wrong_len = max(args.max_wrong_span_len, len(entry.normalized) * args.max_wrong_span_ratio)
    if len(wrong_span) > max_wrong_len:
        return False

    confusable_norms = [normalize_text(item) for item in entry.confusable_terms]
    if any(item and item in hyp_norm for item in confusable_norms):
        return True

    pinyin_sim = similarity(pinyin_key(wrong_span), entry.pinyin)
    char_sim = similarity(wrong_span, entry.normalized)
    return pinyin_sim >= args.min_wrong_pinyin_similarity or char_sim >= args.min_wrong_char_similarity


def extract_errors(args: argparse.Namespace) -> None:
    lexicon_path = Path(args.lexicon)
    input_path = Path(args.input)
    output_path = Path(args.output)
    report_path = Path(args.report)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.parent.mkdir(parents=True, exist_ok=True)

    entries = load_term_entries(lexicon_path, args.min_term_len, args.max_term_len)
    pattern, target_map = build_target_pattern(entries, args.include_aliases)

    row_count = 0
    segment_count = 0
    rows_with_errors: set[str] = set()
    samples_written = 0
    domain_counts = Counter()
    subdomain_counts = Counter()
    term_counts = Counter()
    error_type_counts = Counter()
    category_counts = Counter()
    seen_samples: set[tuple[str, str, str]] = set()

    with input_path.open(encoding="utf-8") as source, output_path.open("w", encoding="utf-8") as sink:
        for line in source:
            row_count += 1
            if args.limit_rows and row_count > args.limit_rows:
                break
            obj = json.loads(line)
            source_key = str(obj.get("key", ""))
            if source_key:
                category_counts[source_key.split("_", 1)[0]] += 1

            for segment in iter_segments(obj, args.use_utts):
                segment_count += 1
                ref = segment["reference_text"]
                hyp = segment["asr_text"]
                ref_norm, ref_map = normalize_with_map(ref)
                hyp_norm = normalize_text(hyp)

                for match in pattern.finditer(ref_norm):
                    target_norm = match.group(0)
                    if needs_ascii_boundary(target_norm) and not has_valid_ascii_boundary(
                        ref_norm, match.start(), match.end()
                    ):
                        continue
                    if target_norm in hyp_norm and not needs_ascii_boundary(target_norm):
                        continue
                    entry = target_map[target_norm]
                    if needs_ascii_boundary(target_norm):
                        has_boundary_match_in_hyp = any(
                            has_valid_ascii_boundary(hyp_norm, hyp_match.start(), hyp_match.end())
                            for hyp_match in re.finditer(re.escape(target_norm), hyp_norm)
                        )
                        if has_boundary_match_in_hyp:
                            continue
                    sample_key = (segment["segment_key"], entry.term_id, str(match.start()))
                    if sample_key in seen_samples:
                        continue
                    seen_samples.add(sample_key)

                    ref_start = ref_map[match.start()] if ref_map else 0
                    ref_end = ref_map[match.end() - 1] + 1 if ref_map else len(ref)
                    wrong_span = known_confusable_span(entry, hyp_norm) or aligned_hyp_span(
                        ref_norm, hyp_norm, match.start(), match.end()
                    )
                    if not is_clean_error_sample(entry, wrong_span, hyp_norm, args):
                        continue
                    error_type = classify_error(entry, wrong_span, hyp_norm)
                    sample_id = stable_id(segment["segment_key"], entry.term_id, str(match.start()), ref, hyp)
                    sample = {
                        "id": sample_id,
                        "source_key": segment["source_key"],
                        "segment_key": segment["segment_key"],
                        "domain": entry.domain,
                        "subdomain": entry.subdomain,
                        "hierarchy_path": entry.hierarchy_path,
                        "target_term": entry.term,
                        "target_term_normalized": entry.normalized,
                        "wrong_span_normalized": wrong_span,
                        "error_type": error_type,
                        "asr_text": hyp,
                        "reference_text": ref,
                        "ref_excerpt": excerpt(ref, ref_start, ref_end),
                        "asr_excerpt": hyp[: min(len(hyp), 160)],
                        "source": str(input_path),
                        "split": args.split,
                    }
                    sink.write(json.dumps(sample, ensure_ascii=False) + "\n")

                    rows_with_errors.add(segment["source_key"])
                    samples_written += 1
                    domain_counts[entry.domain] += 1
                    subdomain_counts[f"{entry.domain} > {entry.subdomain}"] += 1
                    term_counts[f"{entry.domain} > {entry.subdomain} > {entry.term}"] += 1
                    error_type_counts[error_type] += 1

                    if args.max_samples and samples_written >= args.max_samples:
                        break
                if args.max_samples and samples_written >= args.max_samples:
                    break
            if args.max_samples and samples_written >= args.max_samples:
                break

    report = {
        "metadata": {
            "generated_at": now_iso(),
            "input": str(input_path),
            "lexicon": str(lexicon_path),
            "output": str(output_path),
            "row_count": row_count,
            "segment_count": segment_count,
            "samples_written": samples_written,
            "source_rows_with_errors": len(rows_with_errors),
            "min_term_len": args.min_term_len,
            "max_term_len": args.max_term_len,
            "use_utts": args.use_utts,
        },
        "category_counts_top": category_counts.most_common(30),
        "domain_counts": domain_counts.most_common(),
        "subdomain_counts_top": subdomain_counts.most_common(50),
        "term_counts_top": term_counts.most_common(80),
        "error_type_counts": error_type_counts.most_common(),
    }
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["metadata"], ensure_ascii=False, indent=2))


def visible_windows(text: str, min_len: int, max_len: int) -> Iterable[tuple[int, int, str, int, int]]:
    norm_text, index_map = normalize_with_map(text)
    for start in range(len(norm_text)):
        for length in range(min_len, max_len + 1):
            end = start + length
            if end > len(norm_text):
                break
            original_start = index_map[start]
            original_end = index_map[end - 1] + 1
            yield start, end, norm_text[start:end], original_start, original_end


def domain_term_candidates(entries: list[TermEntry], domain: str | None) -> list[TermEntry]:
    if not domain:
        return entries
    filtered = [entry for entry in entries if entry.domain == domain]
    return filtered or entries


def exact_confusable_corrections(
    text: str,
    confusable_index: dict[str, list[dict[str, Any]]],
    domain: str | None,
) -> list[dict[str, Any]]:
    norm_text, index_map = normalize_with_map(text)
    proposals: list[dict[str, Any]] = []
    for wrong_norm, candidates in confusable_index.items():
        start = norm_text.find(wrong_norm)
        while start >= 0:
            end = start + len(wrong_norm)
            valid_candidates = [
                item for item in candidates if not domain or item.get("domain") == domain
            ] or candidates
            candidate = max(valid_candidates, key=lambda item: float(item.get("score", 0)))
            proposals.append(
                {
                    "start": index_map[start],
                    "end": index_map[end - 1] + 1,
                    "wrong": text[index_map[start] : index_map[end - 1] + 1],
                    "correct": candidate["term"],
                    "domain": candidate.get("domain", ""),
                    "subdomain": candidate.get("subdomain", ""),
                    "score": float(candidate.get("score", 0.96)),
                    "reason": "known_confusable",
                }
            )
            start = norm_text.find(wrong_norm, end)
    return proposals


def fuzzy_corrections(
    text: str,
    entries: list[TermEntry],
    domain: str | None,
    min_score: float,
    min_term_len: int,
    max_term_len: int,
) -> list[dict[str, Any]]:
    norm_text = normalize_text(text)
    candidates = domain_term_candidates(entries, domain)
    by_len_prefix: dict[int, dict[str, list[TermEntry]]] = defaultdict(lambda: defaultdict(list))
    for entry in candidates:
        if entry.normalized not in norm_text:
            by_len_prefix[len(entry.normalized)][entry.pinyin[:1]].append(entry)
    candidate_lengths = sorted(length for length in by_len_prefix if min_term_len <= length <= max_term_len)

    proposals: list[dict[str, Any]] = []
    norm_text, index_map = normalize_with_map(text)
    for start in range(len(norm_text)):
        for length in candidate_lengths:
            end = start + length
            if end > len(norm_text):
                break
            window_norm = norm_text[start:end]
            if not window_norm:
                continue
            window_pinyin = pinyin_key(window_norm)
            prefix = window_pinyin[:1]
            if not prefix:
                continue
            original_start = index_map[start]
            original_end = index_map[end - 1] + 1
            for entry in by_len_prefix.get(length, {}).get(prefix, []):
                if window_norm == entry.normalized:
                    continue
                pinyin_sim = similarity(window_pinyin, entry.pinyin)
                if pinyin_sim < 0.66:
                    continue
                char_sim = similarity(window_norm, entry.normalized)
                domain_bonus = 0.1 if domain and entry.domain == domain else 0.0
                score = 0.6 * pinyin_sim + 0.18 * char_sim + 0.12 * entry.asr_weight + domain_bonus
                if score >= min_score:
                    proposals.append(
                        {
                            "start": original_start,
                            "end": original_end,
                            "wrong": text[original_start:original_end],
                            "correct": entry.term,
                            "domain": entry.domain,
                            "subdomain": entry.subdomain,
                            "score": round(score, 4),
                            "reason": "pinyin_fuzzy",
                        }
                    )
    return proposals


def select_non_overlapping(proposals: list[dict[str, Any]], max_replacements: int) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    occupied: list[tuple[int, int]] = []
    for proposal in sorted(
        proposals,
        key=lambda item: (
            -float(item.get("score", 0)),
            -(int(item["end"]) - int(item["start"])),
            int(item["start"]),
        ),
    ):
        start = int(proposal["start"])
        end = int(proposal["end"])
        if start >= end:
            continue
        if any(not (end <= used_start or start >= used_end) for used_start, used_end in occupied):
            continue
        selected.append(proposal)
        occupied.append((start, end))
        if len(selected) >= max_replacements:
            break
    return sorted(selected, key=lambda item: int(item["start"]))


def apply_corrections(text: str, corrections: list[dict[str, Any]]) -> str:
    corrected = text
    for item in sorted(corrections, key=lambda proposal: int(proposal["start"]), reverse=True):
        corrected = corrected[: int(item["start"])] + item["correct"] + corrected[int(item["end"]) :]
    return corrected


def correct_text(
    text: str,
    entries: list[TermEntry],
    confusable_index: dict[str, list[dict[str, Any]]],
    domain: str | None,
    min_score: float,
    min_term_len: int,
    max_term_len: int,
    max_replacements: int,
) -> tuple[str, list[dict[str, Any]]]:
    proposals = exact_confusable_corrections(text, confusable_index, domain)
    proposals.extend(
        fuzzy_corrections(text, entries, domain, min_score, min_term_len, max_term_len)
    )
    corrections = select_non_overlapping(proposals, max_replacements)
    return apply_corrections(text, corrections), corrections


def evaluate(args: argparse.Namespace) -> None:
    index_path = Path(args.index)
    input_path = Path(args.input)
    output_path = Path(args.output)
    report_path = Path(args.report)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.parent.mkdir(parents=True, exist_ok=True)

    entries, confusable_index = load_index(index_path)
    total = 0
    corrected_hits = 0
    changed = 0
    before_cer_sum = 0.0
    after_cer_sum = 0.0
    domain_total = Counter()
    domain_hits = Counter()
    reason_counts = Counter()

    with input_path.open(encoding="utf-8") as source, output_path.open("w", encoding="utf-8") as sink:
        for line in source:
            total += 1
            if args.limit and total > args.limit:
                break
            sample = json.loads(line)
            asr_text = sample["asr_text"]
            ref_text = sample["reference_text"]
            domain = sample.get("domain") if args.use_domain else None
            corrected_text, corrections = correct_text(
                asr_text,
                entries,
                confusable_index,
                domain,
                args.min_score,
                args.min_term_len,
                args.max_term_len,
                args.max_replacements,
            )
            target_norm = normalize_text(sample.get("target_term", ""))
            hit = bool(target_norm and target_norm in normalize_text(corrected_text))
            corrected_hits += int(hit)
            changed += int(corrected_text != asr_text)
            before = cer(asr_text, ref_text)
            after = cer(corrected_text, ref_text)
            before_cer_sum += before
            after_cer_sum += after
            domain_total[sample.get("domain", "")] += 1
            domain_hits[sample.get("domain", "")] += int(hit)
            reason_counts.update(item.get("reason", "") for item in corrections)

            record = {
                **sample,
                "corrected_text": corrected_text,
                "corrections": corrections,
                "target_recovered": hit,
                "cer_before": round(before, 6),
                "cer_after": round(after, 6),
            }
            sink.write(json.dumps(record, ensure_ascii=False) + "\n")

    report = {
        "metadata": {
            "generated_at": now_iso(),
            "input": str(input_path),
            "index": str(index_path),
            "output": str(output_path),
            "total": total,
            "changed": changed,
            "target_recovered": corrected_hits,
            "term_recall_after": round(corrected_hits / total, 4) if total else 0.0,
            "avg_cer_before": round(before_cer_sum / total, 6) if total else 0.0,
            "avg_cer_after": round(after_cer_sum / total, 6) if total else 0.0,
            "avg_cer_delta": round((before_cer_sum - after_cer_sum) / total, 6) if total else 0.0,
            "min_score": args.min_score,
            "use_domain": args.use_domain,
        },
        "domain_recall": [
            {
                "domain": domain,
                "total": count,
                "target_recovered": domain_hits[domain],
                "term_recall_after": round(domain_hits[domain] / count, 4) if count else 0.0,
            }
            for domain, count in domain_total.most_common()
        ],
        "correction_reason_counts": reason_counts.most_common(),
    }
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["metadata"], ensure_ascii=False, indent=2))


def add_common_term_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--min-term-len", type=int, default=3)
    parser.add_argument("--max-term-len", type=int, default=12)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    build_parser = subparsers.add_parser("build-index", help="Build correction indexes from lexicon")
    build_parser.add_argument("--lexicon", type=Path, default=DEFAULT_LEXICON)
    build_parser.add_argument("--output", type=Path, default=DEFAULT_INDEX)
    add_common_term_args(build_parser)
    build_parser.set_defaults(func=build_index)

    extract_parser = subparsers.add_parser(
        "extract-errors", help="Extract domain-term ASR error samples from ref/hyp JSONL"
    )
    extract_parser.add_argument("--input", type=Path, required=True)
    extract_parser.add_argument("--lexicon", type=Path, default=DEFAULT_LEXICON)
    extract_parser.add_argument("--output", type=Path, default=DEFAULT_ERROR_SAMPLES)
    extract_parser.add_argument("--report", type=Path, default=DEFAULT_EXTRACTION_REPORT)
    extract_parser.add_argument("--split", default="train")
    extract_parser.add_argument("--limit-rows", type=int, default=0)
    extract_parser.add_argument("--max-samples", type=int, default=0)
    extract_parser.add_argument("--include-aliases", action="store_true")
    extract_parser.add_argument("--no-use-utts", dest="use_utts", action="store_false")
    extract_parser.add_argument("--keep-empty-wrong-span", action="store_true")
    extract_parser.add_argument("--max-wrong-span-len", type=int, default=8)
    extract_parser.add_argument("--max-wrong-span-ratio", type=int, default=3)
    extract_parser.add_argument("--min-wrong-pinyin-similarity", type=float, default=0.68)
    extract_parser.add_argument("--min-wrong-char-similarity", type=float, default=0.5)
    extract_parser.set_defaults(use_utts=True)
    add_common_term_args(extract_parser)
    extract_parser.set_defaults(func=extract_errors)

    eval_parser = subparsers.add_parser("evaluate", help="Evaluate baseline domain-term corrector")
    eval_parser.add_argument("--input", type=Path, default=DEFAULT_ERROR_SAMPLES)
    eval_parser.add_argument("--index", type=Path, default=DEFAULT_INDEX)
    eval_parser.add_argument("--output", type=Path, default=DEFAULT_PREDICTIONS)
    eval_parser.add_argument("--report", type=Path, default=DEFAULT_EVAL_REPORT)
    eval_parser.add_argument("--limit", type=int, default=0)
    eval_parser.add_argument("--min-score", type=float, default=0.88)
    eval_parser.add_argument("--max-replacements", type=int, default=3)
    eval_parser.add_argument("--no-use-domain", dest="use_domain", action="store_false")
    eval_parser.set_defaults(use_domain=True)
    add_common_term_args(eval_parser)
    eval_parser.set_defaults(func=evaluate)

    return parser.parse_args()


def main() -> None:
    args = parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
