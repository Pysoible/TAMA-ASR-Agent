"""Core TAMA decision process.

This module implements the paper-facing mechanics of TAMA without depending on
the heavy ASR stack: typed temporal memory, uncertainty-triggered spans,
evidence packets, a conservative action policy, and memory write-back.
"""
from __future__ import annotations

import difflib
import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from asr_agent.paths import default_workspace_path


MemoryType = str
MemoryStatus = str


@dataclass
class MemoryItem:
    key: str
    value: str
    type: MemoryType
    speaker: str | None = None
    domain: str | None = None
    timestamp: float = field(default_factory=time.time)
    confidence: float = 0.75
    evidence: dict[str, Any] = field(default_factory=dict)
    lifespan: str = "session"
    status: MemoryStatus = "tentative"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MemoryItem":
        return cls(
            key=str(data.get("key") or data.get("value") or ""),
            value=str(data.get("value") or data.get("term") or data.get("key") or ""),
            type=str(data.get("type") or data.get("memory_type") or "session"),
            speaker=data.get("speaker"),
            domain=data.get("domain"),
            timestamp=float(data.get("timestamp") or time.time()),
            confidence=float(data.get("confidence") or data.get("q") or 0.75),
            evidence=dict(data.get("evidence") or {}),
            lifespan=str(data.get("lifespan") or "session"),
            status=str(data.get("status") or "tentative"),
        )


@dataclass
class SuspiciousSpan:
    span_id: str
    text: str
    start: int
    end: int
    score: float
    reasons: list[str]
    components: dict[str, float]


@dataclass
class EvidenceItem:
    candidate: str
    score: float
    type: MemoryType
    source: str
    confidence: float
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass
class ActionDecision:
    span_id: str
    action: str
    score: float
    candidate: str | None
    rationale: list[str]


def memory_path(session_id: str = "default") -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", session_id or "default")
    return default_workspace_path() / "tama_memory" / f"{safe}.json"


def load_memory(session_id: str = "default") -> list[MemoryItem]:
    path = memory_path(session_id)
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(raw, list):
        return []
    return [MemoryItem.from_dict(item) for item in raw if isinstance(item, dict)]


def save_memory(items: list[MemoryItem], session_id: str = "default") -> None:
    path = memory_path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps([asdict(item) for item in items], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def build_memory_view(
    items: list[MemoryItem],
    *,
    speaker: str | None,
    domain: str | None,
    now: float | None = None,
    max_items: int = 80,
) -> list[MemoryItem]:
    now = now or time.time()
    view: list[MemoryItem] = []
    for item in items:
        if item.status == "blocked":
            continue
        if item.speaker and speaker and item.speaker != speaker:
            continue
        if item.domain and domain and item.domain != domain:
            continue
        if item.lifespan == "session" and now - item.timestamp > 60 * 60 * 12:
            continue
        view.append(item)
    view.sort(key=lambda item: (item.status != "trusted", -item.confidence, -item.timestamp))
    return view[:max_items]


def detect_suspicious_spans(
    text: str,
    *,
    nbest: list[str] | None = None,
    confidence: dict[str, float] | None = None,
    memory_view: list[MemoryItem] | None = None,
    domain_candidates: list[str] | None = None,
    threshold: float = 0.42,
) -> list[SuspiciousSpan]:
    spans: dict[tuple[int, int, str], SuspiciousSpan] = {}
    confidence = confidence or {}
    memory_view = memory_view or []
    domain_candidates = domain_candidates or []

    def add(start: int, end: int, span_text: str, reason: str, value: float) -> None:
        if not span_text.strip():
            return
        key = (start, end, span_text)
        item = spans.get(key)
        if item is None:
            item = SuspiciousSpan(
                span_id=f"s{len(spans) + 1}",
                text=span_text,
                start=start,
                end=end,
                score=0.0,
                reasons=[],
                components={},
            )
            spans[key] = item
        item.components[reason] = max(item.components.get(reason, 0.0), value)
        if reason not in item.reasons:
            item.reasons.append(reason)
        item.score = min(1.0, sum(item.components.values()) / max(len(item.components), 1) + 0.12 * len(item.reasons))

    # Explicit low-confidence spans supplied by the caller.
    for raw_span, conf in confidence.items():
        if not raw_span:
            continue
        idx = text.find(raw_span)
        if idx >= 0 and float(conf) < 0.65:
            add(idx, idx + len(raw_span), raw_span, "low_confidence", 1.0 - float(conf))

    # N-best disagreement is a black-box-friendly uncertainty proxy.
    for alt in nbest or []:
        for old, new in _replacement_chunks(text, alt):
            if old:
                idx = text.find(old)
                if idx >= 0:
                    add(idx, idx + len(old), old, "nbest_disagreement", 0.65)
            elif new:
                add(0, len(text), text, "nbest_insertion", 0.45)

    # English-like fragments are common ASR failure regions in code-switching.
    for match in re.finditer(r"[A-Za-z][A-Za-z0-9_-]*(?:\s+[A-Za-z][A-Za-z0-9_-]*)*", text):
        token = match.group(0)
        if len(token) >= 2:
            add(match.start(), match.end(), token, "rare_or_codeswitch_span", 0.45)

    # Memory conflict: a known value is phonetically/textually close but absent.
    for item in memory_view:
        if item.value and item.value not in text:
            sim = max(_string_similarity(item.value, text), _phonetic_similarity(item.value, text))
            if sim >= 0.42:
                add(0, len(text), text, "memory_conflict", min(0.95, sim))

    # Domain proximity: retrieved domain terms indicate the span may benefit from evidence review.
    if domain_candidates:
        add(0, len(text), text, "domain_candidate_available", 0.5)

    result = [item for item in spans.values() if item.score >= threshold]
    if not result and domain_candidates:
        add(0, len(text), text, "domain_candidate_available", 0.5)
        result = list(spans.values())
    result.sort(key=lambda item: (-item.score, item.start, item.end))
    return result


def retrieve_evidence(
    span: SuspiciousSpan,
    *,
    memory_view: list[MemoryItem],
    domain_candidates: list[str],
    domain: str | None,
    top_k: int = 8,
) -> list[EvidenceItem]:
    evidence: list[EvidenceItem] = []
    for item in memory_view:
        score = _evidence_score(span.text, item.value, item.confidence, item.type, domain, item.domain)
        if score >= 0.18:
            evidence.append(EvidenceItem(item.value, score, item.type, "memory", item.confidence, item.evidence))
    for rank, term in enumerate(domain_candidates[: max(top_k * 2, top_k)]):
        conf = max(0.4, 1.0 - rank * 0.035)
        score = _evidence_score(span.text, term, conf, "domain", domain, domain)
        evidence.append(EvidenceItem(term, score, "domain", "domain_lexicon", conf, {"rank": rank + 1}))
    evidence.sort(key=lambda item: (-item.score, item.type, item.candidate))
    return evidence[:top_k]


def select_action(span: SuspiciousSpan, evidence: list[EvidenceItem], *, interactive: bool = False) -> ActionDecision:
    best = evidence[0] if evidence else None
    competitor = next((item for item in evidence[1:] if best and item.candidate != best.candidate), None)
    margin = best.score - competitor.score if best and competitor else (best.score if best else 0.0)
    rationale: list[str] = list(span.reasons)
    if best:
        rationale.append(f"top_evidence:{best.type}")
    if not best:
        if span.score >= 0.72 and interactive:
            return ActionDecision(span.span_id, "ASK", span.score, None, rationale + ["no_evidence"])
        return ActionDecision(span.span_id, "KEEP", span.score, None, rationale + ["no_evidence"])
    risk = _false_bias_risk(span.text, best.candidate, best.type)
    correct_score = 0.45 * span.score + 0.55 * best.score + 0.10 * margin - 0.35 * risk
    if correct_score >= 0.62 and margin >= 0.06 and risk < 0.55:
        return ActionDecision(span.span_id, "CORRECT", round(correct_score, 4), best.candidate, rationale)
    if interactive and span.score >= 0.65 and best.score >= 0.35:
        return ActionDecision(span.span_id, "ASK", round(correct_score, 4), best.candidate, rationale + ["ambiguous"])
    if best.score >= 0.28:
        return ActionDecision(span.span_id, "RETRIEVE", round(correct_score, 4), best.candidate, rationale + ["evidence_only"])
    return ActionDecision(span.span_id, "IGNORE", round(correct_score, 4), best.candidate, rationale + ["weak_evidence"])


def update_memory(
    memory: list[MemoryItem],
    *,
    original_text: str,
    corrected_text: str,
    decisions: list[ActionDecision],
    speaker: str | None,
    domain: str | None,
    user_confirmed: bool = False,
) -> tuple[list[MemoryItem], list[dict[str, Any]]]:
    updates: list[dict[str, Any]] = []
    existing = {(item.type, item.key, item.value, item.speaker, item.domain): item for item in memory}

    def put(item: MemoryItem) -> None:
        key = (item.type, item.key, item.value, item.speaker, item.domain)
        previous = existing.get(key)
        if previous:
            previous.confidence = max(previous.confidence, item.confidence)
            previous.timestamp = item.timestamp
            previous.status = _stronger_status(previous.status, item.status)
            updates.append({"status": previous.status, "type": previous.type, "value": previous.value, "op": "refresh"})
        else:
            existing[key] = item
            memory.append(item)
            updates.append({"status": item.status, "type": item.type, "value": item.value, "op": "write"})

    if corrected_text != original_text:
        status = "trusted" if user_confirmed else "tentative"
        confidence = 0.96 if user_confirmed else 0.78
        put(MemoryItem(
            key=original_text,
            value=corrected_text,
            type="correction",
            speaker=speaker,
            domain=domain,
            confidence=confidence,
            evidence={"original": original_text, "corrected": corrected_text},
            lifespan="persistent",
            status=status,
        ))

    for decision in decisions:
        if decision.action == "CORRECT" and decision.candidate:
            put(MemoryItem(
                key=decision.candidate,
                value=decision.candidate,
                type="session",
                speaker=speaker,
                domain=domain,
                confidence=max(0.7, decision.score),
                evidence={"action": decision.action, "rationale": decision.rationale},
                lifespan="session",
                status="tentative",
            ))
        elif decision.action in {"IGNORE", "RETRIEVE"} and decision.candidate:
            status = "blocked" if decision.action == "IGNORE" else "pending"
            put(MemoryItem(
                key=decision.candidate,
                value=decision.candidate,
                type="correction",
                speaker=speaker,
                domain=domain,
                confidence=0.45,
                evidence={"action": decision.action, "span_id": decision.span_id},
                lifespan="session",
                status=status,
            ))
    return memory, updates


def run_decision_process(
    *,
    text: str,
    memory_items: list[dict[str, Any]] | None = None,
    domain_candidates: list[str] | None = None,
    nbest: list[str] | None = None,
    confidence: dict[str, float] | None = None,
    speaker: str | None = None,
    domain: str | None = None,
    session_id: str = "default",
    persist_memory: bool = True,
    interactive: bool = False,
    corrected_text: str | None = None,
    user_confirmed: bool = False,
    top_k: int = 8,
) -> dict[str, Any]:
    base_memory = load_memory(session_id) if persist_memory else []
    if memory_items:
        base_memory.extend(MemoryItem.from_dict(item) for item in memory_items)
    view = build_memory_view(base_memory, speaker=speaker, domain=domain)
    spans = detect_suspicious_spans(
        text,
        nbest=nbest,
        confidence=confidence,
        memory_view=view,
        domain_candidates=domain_candidates,
    )
    packets: dict[str, list[EvidenceItem]] = {}
    decisions: list[ActionDecision] = []
    for span in spans:
        evidence = retrieve_evidence(
            span,
            memory_view=view,
            domain_candidates=domain_candidates or [],
            domain=domain,
            top_k=top_k,
        )
        packets[span.span_id] = evidence
        decisions.append(select_action(span, evidence, interactive=interactive))

    evidence_streams = build_evidence_streams(
        spans=spans,
        memory_view=view,
        domain_candidates=domain_candidates or [],
        nbest=nbest or [],
        confidence=confidence or {},
        speaker=speaker,
        domain=domain,
    )
    joint_decision = joint_decision_summary(evidence_streams, decisions)
    final_text = corrected_text if corrected_text is not None else text
    new_memory, updates = update_memory(
        base_memory,
        original_text=text,
        corrected_text=final_text,
        decisions=decisions,
        speaker=speaker,
        domain=domain,
        user_confirmed=user_confirmed,
    )
    if persist_memory:
        save_memory(new_memory, session_id)

    return {
        "agentic_formulation": agentic_formulation(),
        "evidence_streams": evidence_streams,
        "joint_decision": joint_decision,
        "memory_view": [asdict(item) for item in view],
        "suspicious_spans": [asdict(span) for span in spans],
        "evidence_packets": {sid: [asdict(item) for item in items] for sid, items in packets.items()},
        "actions": [asdict(item) for item in decisions],
        "memory_updates": updates,
        "audit_trail": {
            "session_id": session_id,
            "speaker": speaker,
            "domain": domain,
            "n_spans": len(spans),
            "n_actions": len(decisions),
            "persist_memory": persist_memory,
        },
    }


def build_evidence_streams(
    *,
    spans: list[SuspiciousSpan],
    memory_view: list[MemoryItem],
    domain_candidates: list[str],
    nbest: list[str],
    confidence: dict[str, float],
    speaker: str | None,
    domain: str | None,
) -> dict[str, dict[str, Any]]:
    """Summarize the four evidence streams used by the decision policy."""
    span_reasons = {reason for span in spans for reason in span.reasons}
    low_confidence = {
        span: conf
        for span, conf in confidence.items()
        if span and float(conf) < 0.65
    }
    audio_signals = [
        signal
        for signal in ["timestamped_span", "speaker_scope", "phonetic_plausibility"]
        if signal != "speaker_scope" or speaker
    ]
    if "nbest_disagreement" in span_reasons or nbest:
        audio_signals.append("alternative_supported_span")
    if not audio_signals and spans:
        audio_signals.append("span_localization_proxy")

    asr_signals = sorted(
        signal for signal in span_reasons
        if signal in {"low_confidence", "nbest_disagreement", "nbest_insertion", "rare_or_codeswitch_span"}
    )
    if low_confidence and "low_confidence" not in asr_signals:
        asr_signals.append("low_confidence")

    memory_types = sorted({item.type for item in memory_view})
    return {
        "audio_evidence": {
            "available": bool(spans or nbest or speaker),
            "signals": audio_signals,
            "speaker": speaker,
            "localized_spans": len(spans),
        },
        "asr_uncertainty": {
            "available": bool(asr_signals or low_confidence or nbest),
            "signals": asr_signals,
            "low_confidence": low_confidence,
            "nbest_count": len(nbest),
        },
        "temporal_memory": {
            "available": bool(memory_view),
            "signals": memory_types,
            "items": len(memory_view),
            "trusted_items": sum(1 for item in memory_view if item.status == "trusted"),
        },
        "domain_knowledge": {
            "available": bool(domain_candidates or domain),
            "signals": ["phonetic_semantic_lexicon"] if domain_candidates else [],
            "domain": domain,
            "candidates": domain_candidates[:8],
        },
    }


def joint_decision_summary(
    evidence_streams: dict[str, dict[str, Any]],
    decisions: list[ActionDecision],
) -> dict[str, Any]:
    available = [name for name, stream in evidence_streams.items() if stream.get("available")]
    return {
        "policy": "four_stream_evidence_policy",
        "available_streams": available,
        "coverage": len(available),
        "requires_agreement_for_correction": True,
        "actions": [decision.action for decision in decisions],
        "corrections": sum(1 for decision in decisions if decision.action == "CORRECT"),
        "risk_control": ["keep_when_confident", "ask_when_ambiguous", "block_weak_evidence", "conservative_writeback"],
    }


def agentic_formulation() -> dict[str, Any]:
    """Describe why TAMA is an agentic ASR process, not text-only rewriting."""
    return {
        "claim": "LLM can serve as the policy or reasoning module, but the ASR task requires joint decisions over audio evidence, ASR uncertainty, temporal memory, and domain knowledge.",
        "llm_role": "policy_or_reasoning_module",
        "llm_alone_limitation": [
            "single-call rewriting has no persistent memory state",
            "text-only input discards audio timestamps, uncertainty, alternatives, and speaker evidence",
            "always-on generation lacks explicit no-op, ask, and write-back decisions",
            "uncontrolled prompts cannot enforce conservative memory updates",
        ],
        "required_state": [
            "audio_evidence",
            "audio_grounding",
            "asr_uncertainty",
            "temporal_memory",
            "domain_knowledge",
            "memory_write_policy",
            "audit_trail",
        ],
        "tool_interfaces": [
            {
                "name": "audio_evidence_extractor",
                "role": "localize suspicious spans with timestamps, confidence, n-best, lattice, or speaker cues",
            },
            {
                "name": "memory_retriever",
                "role": "retrieve speaker, session, domain, and correction evidence instead of dumping all history into a prompt",
            },
            {
                "name": "domain_lexicon_retriever",
                "role": "retrieve phonetic-semantic candidate terms under domain constraints",
            },
            {
                "name": "write_policy",
                "role": "write trusted, tentative, pending, or blocked memory items conservatively",
            },
        ],
        "agent_actions": ["KEEP", "RETRIEVE", "CORRECT", "ASK", "WRITE", "IGNORE"],
    }


def _replacement_chunks(left: str, right: str) -> list[tuple[str, str]]:
    chunks: list[tuple[str, str]] = []
    matcher = difflib.SequenceMatcher(None, left, right, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "replace":
            chunks.append((left[i1:i2], right[j1:j2]))
        elif tag == "delete":
            chunks.append((left[i1:i2], ""))
        elif tag == "insert":
            chunks.append(("", right[j1:j2]))
    return chunks


def _string_similarity(left: str, right: str) -> float:
    if not left or not right:
        return 0.0
    if left in right or right in left:
        return 0.75
    return difflib.SequenceMatcher(None, left, right, autojunk=False).ratio()


def _phonetic_similarity(left: str, right: str) -> float:
    try:
        from pypinyin import lazy_pinyin
    except Exception:
        return _string_similarity(left, right)
    l_py = " ".join(lazy_pinyin(left, errors="default"))
    r_py = " ".join(lazy_pinyin(right, errors="default"))
    return _string_similarity(l_py, r_py)


def _evidence_score(
    span_text: str,
    candidate: str,
    confidence: float,
    memory_type: str,
    domain: str | None,
    item_domain: str | None,
) -> float:
    textual = _string_similarity(span_text, candidate)
    phonetic = _phonetic_similarity(span_text, candidate)
    type_bonus = {
        "correction": 0.18,
        "domain": 0.14,
        "session": 0.11,
        "speaker": 0.10,
    }.get(memory_type, 0.05)
    domain_bonus = 0.08 if domain and item_domain and domain == item_domain else 0.0
    score = 0.34 * textual + 0.36 * phonetic + 0.20 * confidence + type_bonus + domain_bonus
    return round(min(1.0, score), 4)


def _false_bias_risk(span_text: str, candidate: str, memory_type: str) -> float:
    if memory_type == "correction":
        return 0.12
    if candidate in span_text or span_text in candidate:
        return 0.18
    if len(candidate) <= 2:
        return 0.48
    sim = max(_string_similarity(span_text, candidate), _phonetic_similarity(span_text, candidate))
    return round(max(0.1, 0.75 - sim), 4)


def _stronger_status(left: str, right: str) -> str:
    order = {"blocked": 0, "pending": 1, "tentative": 2, "trusted": 3}
    return left if order.get(left, 0) >= order.get(right, 0) else right
