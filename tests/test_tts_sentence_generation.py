from asr_agent.tools import asr_tools
import random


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


def test_select_terms_for_tts_samples_from_high_score_pool() -> None:
    items = [
        {"term": "甲", "domain": "建筑", "auto_meta": {"final_score": 0.96}},
        {"term": "乙", "domain": "建筑", "auto_meta": {"final_score": 0.93}},
        {"term": "丙", "domain": "建筑", "auto_meta": {"final_score": 0.91}},
        {"term": "丁", "domain": "建筑", "auto_meta": {"final_score": 0.74}},
        {"term": "戊", "domain": "建筑", "auto_meta": {"final_score": 0.58}},
    ]

    selected = asr_tools._select_terms_for_tts(items, per_domain=1, rng=random.Random(7))

    assert len(selected) == 1
    assert selected[0]["term"] in {"甲", "乙", "丙"}


def test_rank_generated_candidates_filters_overly_obscure_terms(monkeypatch) -> None:
    monkeypatch.setattr(
        asr_tools,
        "_candidate_generation_features",
        lambda term: {
            "窨井盖": {"heuristic_confusability": 0.82, "confusion_pinyin": 0.0, "char_rarity": 0.34, "length_shape": 0.8},
            "稀浆封层": {"heuristic_confusability": 0.8, "confusion_pinyin": 0.45, "char_rarity": 0.08, "length_shape": 0.8},
            "坍落度": {"heuristic_confusability": 0.76, "confusion_pinyin": 0.32, "char_rarity": 0.1, "length_shape": 0.8},
        }[term],
    )

    ranked = asr_tools._rank_generated_candidates("路建", ["窨井盖", "稀浆封层", "坍落度"], limit=3)

    assert ranked == ["稀浆封层", "坍落度"]


def test_rank_generated_candidates_rejects_low_confusion_niche_terms(monkeypatch) -> None:
    monkeypatch.setattr(
        asr_tools,
        "_candidate_generation_features",
        lambda term: {
            "檩条": {"heuristic_confusability": 0.66, "confusion_pinyin": 0.05, "char_rarity": 0.24, "length_shape": 1.0},
            "吨构机": {"heuristic_confusability": 0.82, "confusion_pinyin": 0.41, "char_rarity": 0.08, "length_shape": 1.0},
            "坍落度": {"heuristic_confusability": 0.76, "confusion_pinyin": 0.32, "char_rarity": 0.1, "length_shape": 0.8},
        }[term],
    )

    ranked = asr_tools._rank_generated_candidates("建筑", ["檩条", "吨构机", "坍落度"], limit=3)

    assert ranked == ["吨构机", "坍落度"]
