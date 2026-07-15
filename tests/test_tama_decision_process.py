from __future__ import annotations

import asyncio
from pathlib import Path

from asr_agent.orchestrator import AsrAgentOrchestrator
from asr_agent.tools import asr_tools, tama


def test_memory_view_filters_by_speaker_domain_and_blocked_status() -> None:
    items = [
        tama.MemoryItem(key="qwen", value="Qwen-Audio", type="speaker", speaker="S1", domain="AI", status="trusted"),
        tama.MemoryItem(key="lora", value="LoRA", type="domain", speaker=None, domain="AI", status="trusted"),
        tama.MemoryItem(key="wrong", value="Laura", type="correction", speaker="S1", domain="AI", status="blocked"),
        tama.MemoryItem(key="other", value="企微", type="domain", speaker="S2", domain="retail", status="trusted"),
    ]

    view = tama.build_memory_view(items, speaker="S1", domain="AI")

    assert {item.value for item in view} == {"Qwen-Audio", "LoRA"}


def test_uncertainty_trigger_and_evidence_packet_from_domain_lexicon() -> None:
    memory = [
        tama.MemoryItem(
            key="Laura",
            value="LoRA",
            type="correction",
            speaker="S2",
            domain="AI",
            confidence=0.95,
            status="trusted",
        )
    ]
    view = tama.build_memory_view(memory, speaker="S2", domain="AI")
    spans = tama.detect_suspicious_spans(
        "Right, we will use Laura for efficient training.",
        nbest=["Right, we will use LoRA for efficient training."],
        confidence={"Laura": 0.42},
        memory_view=view,
        domain_candidates=["LoRA", "Qwen-Audio"],
    )
    laura_span = next(span for span in spans if span.text == "Laura")
    evidence = tama.retrieve_evidence(laura_span, memory_view=view, domain_candidates=["LoRA", "Qwen-Audio"], domain="AI")

    assert spans
    assert any("low_confidence" in span.reasons or "nbest_disagreement" in span.reasons for span in spans)
    assert evidence[0].candidate == "LoRA"
    assert evidence[0].type in {"correction", "domain"}


def test_policy_corrects_when_temporal_evidence_is_strong() -> None:
    span = tama.SuspiciousSpan(
        span_id="s1",
        text="Laura",
        start=0,
        end=5,
        score=0.88,
        reasons=["low_confidence", "nbest_disagreement"],
        components={},
    )
    evidence = [
        tama.EvidenceItem(
            candidate="LoRA",
            score=0.93,
            type="correction",
            source="memory",
            confidence=0.96,
        )
    ]

    action = tama.select_action(span, evidence)

    assert action.action == "CORRECT"
    assert action.candidate == "LoRA"


def test_decision_process_exposes_why_agent_not_text_only_llm() -> None:
    result = tama.run_decision_process(
        text="Right, we will use Laura for efficient training.",
        speaker="S2",
        domain="AI",
        domain_candidates=["LoRA"],
        nbest=["Right, we will use LoRA for efficient training."],
        confidence={"Laura": 0.42},
        memory_items=[{
            "key": "Laura",
            "value": "LoRA",
            "type": "correction",
            "speaker": "S2",
            "domain": "AI",
            "confidence": 0.95,
            "status": "trusted",
        }],
        persist_memory=False,
    )

    formulation = result["agentic_formulation"]

    assert formulation["llm_role"] == "policy_or_reasoning_module"
    assert "generate_rewrite" not in formulation["agent_actions"]
    assert {"KEEP", "RETRIEVE", "CORRECT", "ASK", "WRITE", "IGNORE"} <= set(formulation["agent_actions"])
    assert "audio_grounding" in formulation["required_state"]
    assert "memory_write_policy" in formulation["required_state"]
    assert any(tool["name"] == "audio_evidence_extractor" for tool in formulation["tool_interfaces"])
    assert any(tool["name"] == "memory_retriever" for tool in formulation["tool_interfaces"])


def test_decision_process_returns_four_stream_evidence_state() -> None:
    result = tama.run_decision_process(
        text="Right, we will use Laura for efficient training.",
        speaker="S2",
        domain="AI",
        domain_candidates=["LoRA"],
        nbest=["Right, we will use LoRA for efficient training."],
        confidence={"Laura": 0.42},
        memory_items=[{
            "key": "Laura",
            "value": "LoRA",
            "type": "correction",
            "speaker": "S2",
            "domain": "AI",
            "confidence": 0.95,
            "status": "trusted",
        }],
        persist_memory=False,
    )

    streams = result["evidence_streams"]
    joint = result["joint_decision"]

    assert set(streams) == {"audio_evidence", "asr_uncertainty", "temporal_memory", "domain_knowledge"}
    assert streams["audio_evidence"]["available"] is True
    assert streams["asr_uncertainty"]["available"] is True
    assert streams["temporal_memory"]["available"] is True
    assert streams["domain_knowledge"]["available"] is True
    assert "low_confidence" in streams["asr_uncertainty"]["signals"]
    assert streams["temporal_memory"]["items"] >= 1
    assert streams["domain_knowledge"]["candidates"] == ["LoRA"]
    assert joint["policy"] == "four_stream_evidence_policy"
    assert joint["coverage"] == 4
    assert "audio_evidence" in joint["available_streams"]


def test_memory_writeback_marks_user_confirmed_correction_as_trusted() -> None:
    memory, updates = tama.update_memory(
        [],
        original_text="We used Laura.",
        corrected_text="We used LoRA.",
        decisions=[],
        speaker="S2",
        domain="AI",
        user_confirmed=True,
    )

    assert memory[0].type == "correction"
    assert memory[0].status == "trusted"
    assert updates[0]["op"] == "write"


def test_tama_process_turn_wraps_existing_correction_backend(monkeypatch) -> None:
    def fake_resolve(text: str, retrieved: list[str], domain: str | None = None) -> tuple[str, str]:
        assert retrieved[0] == "LoRA"
        return text.replace("Laura", "LoRA"), "dictionary_hint"

    monkeypatch.setattr(asr_tools, "_resolve_correction", fake_resolve)

    result = asr_tools.tama_process_turn({
        "text": "Right, we will use Laura for efficient training.",
        "speaker": "S2",
        "session_id": "unit-test",
        "domain": "AI",
        "domain_candidates": ["LoRA", "Qwen-Audio"],
        "nbest": ["Right, we will use LoRA for efficient training."],
        "confidence": {"Laura": 0.4},
        "memory_items": [{
            "key": "Laura",
            "value": "LoRA",
            "type": "correction",
            "speaker": "S2",
            "domain": "AI",
            "confidence": 0.95,
            "status": "trusted",
        }],
        "persist_memory": False,
    })

    assert result["ok"] is True
    assert result["corrected_text"] == "Right, we will use LoRA for efficient training."
    assert any(action["action"] == "CORRECT" for action in result["actions"])
    assert result["memory_updates"]


def test_tama_process_turn_does_not_use_legacy_dictionary_by_default(monkeypatch) -> None:
    called = {"legacy": False}

    def fail_legacy_retrieval(**_: object) -> tuple[list[str], str | None, str | None, str | None]:
        called["legacy"] = True
        raise AssertionError("TAMA must not call the legacy domain dictionary by default")

    monkeypatch.setattr(asr_tools, "_retrieve_domain_candidates", fail_legacy_retrieval)

    result = asr_tools.tama_process_turn({
        "text": "Right, we will use Laura for efficient training.",
        "speaker": "S2",
        "session_id": "unit-test",
        "domain": "AI",
        "nbest": ["Right, we will use LoRA for efficient training."],
        "confidence": {"Laura": 0.4},
        "persist_memory": False,
    })

    assert result["domain_candidate_source"] == "asr_context_fallback"
    assert called["legacy"] is False
    assert "LoRA" in result["retrieved"]
    assert "LoRA" in result["evidence_streams"]["domain_knowledge"]["candidates"]
    assert result["evidence_streams"]["domain_knowledge"]["available"] is True


def test_tama_process_turn_can_opt_into_legacy_dictionary(monkeypatch) -> None:
    called = {"legacy": False}

    def fake_legacy_retrieval(**_: object) -> tuple[list[str], str | None, str | None, str | None]:
        called["legacy"] = True
        return ["LoRA"], "AI", None, "AI"

    monkeypatch.setattr(asr_tools, "_retrieve_domain_candidates", fake_legacy_retrieval)

    result = asr_tools.tama_process_turn({
        "text": "Right, we will use Laura for efficient training.",
        "speaker": "S2",
        "session_id": "unit-test",
        "domain": "AI",
        "use_legacy_dictionary": True,
        "persist_memory": False,
    })

    assert called["legacy"] is True
    assert result["domain_candidate_source"] == "legacy_dictionary"
    assert result["retrieved"] == ["LoRA"]


def test_orchestrator_runs_tama_turn_off_thread(monkeypatch, tmp_path: Path) -> None:
    captured: dict[str, object] = {}

    def fake_process(args: dict[str, object]) -> dict[str, object]:
        captured.update(args)
        return {"ok": True, "final_text": "Qwen-Audio"}

    monkeypatch.setattr(asr_tools, "tama_process_turn", fake_process)
    orchestrator = AsrAgentOrchestrator(tmp_path)

    result = asyncio.run(orchestrator.run_tama_turn({
        "text": "Q word audio",
        "session_id": "demo-session",
        "speaker": "S1",
        "domain": "AI",
        "nbest": ["Qwen-Audio", "Q word audio"],
        "confidence": {"Q word audio": 0.42},
    }))

    assert result["final_text"] == "Qwen-Audio"
    assert captured["session_id"] == "demo-session"
    assert captured["speaker"] == "S1"
    assert captured["nbest"] == ["Qwen-Audio", "Q word audio"]


def test_orchestrator_runs_audio_first_tama_turn(monkeypatch, tmp_path: Path) -> None:
    transcribe_params: dict[str, object] = {}
    tama_params: dict[str, object] = {}

    def fake_transcribe(args: dict[str, object]) -> dict[str, object]:
        transcribe_params.update(args)
        assert args["two_pass"] is False
        return {
            "ok": True,
            "audio": "/tmp/demo.wav",
            "pass1_text": "Right, we will use Laura for efficient training.",
            "final_text": "Right, we will use Laura for efficient training.",
            "nbest": ["Right, we will use LoRA for efficient training."],
            "confidence": {"Laura": 0.42},
            "speaker": "S2",
            "domain": "AI",
            "domain_candidates": ["LoRA"],
        }

    def fake_tama(args: dict[str, object]) -> dict[str, object]:
        tama_params.update(args)
        return {
            "ok": True,
            "final_text": "Right, we will use LoRA for efficient training.",
            "joint_decision": {"policy": "four_stream_evidence_policy", "coverage": 4},
        }

    monkeypatch.setattr("asr_agent.tools.audio_asr.transcribe_audio", fake_transcribe)
    monkeypatch.setattr(asr_tools, "tama_process_turn", fake_tama)
    orchestrator = AsrAgentOrchestrator(tmp_path)

    result = asyncio.run(orchestrator.run_tama_audio_turn({
        "audio": "/tmp/demo.wav",
        "session_id": "audio-session",
        "domain": "AI",
        "persist_memory": False,
    }))

    assert result["ok"] is True
    assert result["mode"] == "audio_first"
    assert result["asr_observation"]["text"] == "Right, we will use Laura for efficient training."
    assert result["tama_result"]["final_text"] == "Right, we will use LoRA for efficient training."
    assert transcribe_params["audio"] == "/tmp/demo.wav"
    assert tama_params["text"] == "Right, we will use Laura for efficient training."
    assert tama_params["nbest"] == ["Right, we will use LoRA for efficient training."]
    assert tama_params["confidence"] == {"Laura": 0.42}
    assert tama_params["speaker"] == "S2"
    assert tama_params["domain_candidates"] == ["LoRA"]


def test_orchestrator_demo_asr_observation_has_audio_evidence_and_domain_memory(monkeypatch, tmp_path: Path) -> None:
    tama_params: dict[str, object] = {}

    def fake_tama(args: dict[str, object]) -> dict[str, object]:
        tama_params.update(args)
        return {
            "ok": True,
            "final_text": "Let's try Qwen-Audio with LoRA fine-tuning.",
            "joint_decision": {"policy": "four_stream_evidence_policy", "coverage": 4},
        }

    monkeypatch.setattr(asr_tools, "tama_process_turn", fake_tama)
    orchestrator = AsrAgentOrchestrator(tmp_path)

    result = asyncio.run(orchestrator.run_tama_audio_turn({
        "audio": "/tmp/demo.wav",
        "session_id": "demo-audio",
        "domain_memory": ["Qwen-Audio", "LoRA"],
        "demo_asr": True,
        "persist_memory": False,
    }))

    observation = result["asr_observation"]

    assert result["ok"] is True
    assert result["asr_result"]["source"] == "demo_asr_observation"
    assert observation["source"] == "demo_asr_observation"
    assert observation["timestamps"]
    assert observation["confidence"]["Laura"] == 0.42
    assert observation["speaker_segments"][0]["speaker"] == "S1"
    assert observation["domain_candidates"] == ["Qwen-Audio", "LoRA"]
    assert tama_params["domain_candidates"] == ["Qwen-Audio", "LoRA"]
