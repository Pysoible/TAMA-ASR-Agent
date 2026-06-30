from asr_agent.tools.asr_tools import _constrain_correction_to_retrieved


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
