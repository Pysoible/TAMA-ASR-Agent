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


def test_batch_synthesize_preserves_task_exceptions(monkeypatch) -> None:
    async def fake_synthesize(sentence: str, output_path: str, voice: str, retries: int = 3):
        if sentence == "坏句子":
            raise RuntimeError("boom")
        return {"ok": True, "audio_file": output_path, "size_bytes": 12}

    monkeypatch.setattr(asr_tools, "_synthesize_one", fake_synthesize)

    results = asr_tools._batch_synthesize(
        [
            (0, 0, "好句子", "/tmp/good.mp3", "zh-CN-XiaoxiaoNeural"),
            (0, 1, "坏句子", "/tmp/bad.mp3", "zh-CN-XiaoxiaoNeural"),
        ],
        concurrency=2,
    )

    assert results[(0, 0)]["ok"] is True
    assert results[(0, 1)] == {"ok": False, "error": "boom"}
