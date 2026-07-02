from asr_agent.tools import asr_tools


def test_generate_sentences_deduplicates_and_caps_count(monkeypatch) -> None:
    replies = iter(
        [
            "请尽快接入热线平台。",
            "请尽快接入热线平台。",
            None,
            "热线平台已同步到值班系统。",
            "群众来电统一转到热线平台。",
        ]
    )

    monkeypatch.setattr(
        asr_tools,
        "_generate_one_sentence",
        lambda term, domain=None: next(replies),
    )

    sentences = asr_tools._generate_sentences("热线", "政务服务", count=3)

    assert sentences == [
        "请尽快接入热线平台。",
        "热线平台已同步到值班系统。",
        "群众来电统一转到热线平台。",
    ]


def test_generate_sentences_falls_back_when_llm_returns_nothing(monkeypatch) -> None:
    monkeypatch.setattr(
        asr_tools,
        "_generate_one_sentence",
        lambda term, domain=None: None,
    )

    sentences = asr_tools._generate_sentences("劣后级", "金融行业", count=3)

    assert len(sentences) == 3
    assert len(set(sentences)) == 3
    assert all("劣后级" in sentence for sentence in sentences)
