from typing import Optional

from asr_agent.tools.asr_tools import (
    _constrain_correction_to_retrieved,
    _infer_domain,
    _infer_text_domain_hint,
    _merge_adjacent_chinese,
    _resolve_correction,
)


def test_rejects_fabricated_replacement_outside_retrieved_terms() -> None:
    original = "为推动经济社会高质量发展，财政局弱线加强了政策统筹协调。"
    corrected = "为推动经济社会高质量发展，财政局落实加强了政策统筹协调。"

    constrained = _constrain_correction_to_retrieved(
        original,
        corrected,
        [],
    )

    assert constrained == original


def test_keeps_phonetically_similar_replacement_even_if_not_retrieved() -> None:
    original = "群众来电统一接入弱线平台。"
    corrected = "群众来电统一接入热线平台。"

    constrained = _constrain_correction_to_retrieved(
        original,
        corrected,
        [],
    )

    assert constrained == corrected


def test_keeps_retrieved_term_replacement() -> None:
    original = "群众来电统一接入弱线平台。"
    corrected = "群众来电统一接入热线平台。"

    constrained = _constrain_correction_to_retrieved(
        original,
        corrected,
        ["热线"],
    )

    assert constrained == corrected


def test_merge_adjacent_chinese_only_extends_single_char_replacements() -> None:
    segments = [
        {"kind": "replace", "original": "前卫", "corrected": "企微"},
        {"kind": "equal", "original": "还有小米", "corrected": "还有小米"},
    ]

    merged = _merge_adjacent_chinese(segments)

    assert merged[0]["original"] == "前卫"
    assert merged[0]["corrected"] == "企微"
    assert merged[1]["original"] == "还有小米"


def test_infer_domain_requires_clear_lead() -> None:
    class FakeRetriever:
        index = [
            ("", "企微", 1.0, "商贸与零售行业"),
            ("", "导购", 1.0, "商贸与零售行业"),
            ("", "社群运营", 1.0, "商贸与零售行业"),
            ("", "千问", 1.0, "信息传输、软件和信息技术服务业"),
            ("", "大模型", 1.0, "信息传输、软件和信息技术服务业"),
            ("", "智能体", 1.0, "信息传输、软件和信息技术服务业"),
        ]

        def retrieve(self, text: str, domain_label=None, k: int = 30):
            return ["企微", "千问", "导购", "大模型", "社群运营", "智能体"][:k]

    inferred, raw = _infer_domain(FakeRetriever(), "前卫还有小米也做了一个", 30)

    assert inferred is None
    assert raw[:2] == ["企微", "千问"]


def test_infer_domain_prefers_tech_when_text_has_model_cues() -> None:
    class FakeRetriever:
        index = [
            ("", "企微", 1.0, "商贸与零售行业"),
            ("", "导购", 1.0, "商贸与零售行业"),
            ("", "千问", 1.0, "信息传输、软件和信息技术服务业"),
            ("", "大模型", 1.0, "信息传输、软件和信息技术服务业"),
        ]

        def retrieve(self, text: str, domain_label=None, k: int = 30):
            return ["企微", "千问", "导购", "大模型"][:k]

    inferred, _ = _infer_domain(FakeRetriever(), "前卫还有小米也做了一个模型", 30)

    assert inferred == "信息传输、软件和信息技术服务业"


def test_infer_text_domain_hint_from_semantic_cues() -> None:
    hint = _infer_text_domain_hint("前卫还有小米也做了一个模型")

    assert hint == "信息传输、软件和信息技术服务业"


def test_resolve_correction_prefers_model_judgment_before_dictionary(monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_llm_correct(text: str, terms: list[str], domain: Optional[str] = None) -> str:
        calls.append(list(terms))
        if not terms:
            return "千问还有小米也做了一个模型"
        return "企微还有小米也做了一个模型"

    monkeypatch.setattr("asr_agent.tools.asr_tools._llm_correct", fake_llm_correct)

    corrected, source = _resolve_correction(
        "前卫还有小米也做了一个模型",
        ["企微"],
        "信息传输、软件和信息技术服务业",
    )

    assert corrected == "千问还有小米也做了一个模型"
    assert source == "model_first"
    assert calls == [[]]


def test_resolve_correction_falls_back_to_dictionary_when_model_makes_no_change(monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_llm_correct(text: str, terms: list[str], domain: Optional[str] = None) -> str:
        calls.append(list(terms))
        if not terms:
            return text
        return "群众来电统一接入热线平台"

    monkeypatch.setattr("asr_agent.tools.asr_tools._llm_correct", fake_llm_correct)

    corrected, source = _resolve_correction(
        "群众来电统一接入弱线平台",
        ["热线"],
        None,
    )

    assert corrected == "群众来电统一接入热线平台"
    assert source == "dictionary_hint"
    assert calls == [[], ["热线"]]


def test_resolve_correction_uses_semantic_retry_before_dictionary(monkeypatch) -> None:
    llm_calls: list[list[str]] = []
    semantic_calls: list[Optional[str]] = []

    def fake_llm_correct(text: str, terms: list[str], domain: Optional[str] = None) -> str:
        llm_calls.append(list(terms))
        return text

    def fake_llm_correct_semantic(text: str, domain: Optional[str] = None) -> str:
        semantic_calls.append(domain)
        return "千问还有小米也做了一个模型"

    monkeypatch.setattr("asr_agent.tools.asr_tools._llm_correct", fake_llm_correct)
    monkeypatch.setattr("asr_agent.tools.asr_tools._llm_correct_semantic", fake_llm_correct_semantic)

    corrected, source = _resolve_correction(
        "前卫还有小米也做了一个模型",
        ["企微"],
        "信息传输、软件和信息技术服务业",
    )

    assert corrected == "千问还有小米也做了一个模型"
    assert source == "semantic_retry"
    assert llm_calls == [[]]
    assert semantic_calls == ["信息传输、软件和信息技术服务业"]
