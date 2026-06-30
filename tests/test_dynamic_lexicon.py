import json
from pathlib import Path

import pytest

from dynamic_lexicon.core import LexiconStore


def write_base(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "metadata": {"term_count": 2},
                "terms": [
                    {
                        "term_id": "term-1",
                        "term": "容积率",
                        "domain": "房产",
                        "subdomain": "房地产开发经营",
                        "aliases": [],
                        "confusable_terms": ["融资率"],
                        "priority": "high",
                        "asr_weight": 0.92,
                        "review_status": "candidate",
                        "classification_standard": "GB/T 4754-2017",
                        "division_code": "70",
                        "division_name": "房地产业",
                    },
                    {
                        "term_id": "term-2",
                        "term": "发改委",
                        "domain": "公共事业与政府机构",
                        "subdomain": "国家机构",
                        "aliases": [],
                        "confusable_terms": ["发改为"],
                        "priority": "high",
                        "asr_weight": 0.92,
                        "review_status": "candidate",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def test_imports_existing_terms_as_approved(tmp_path: Path) -> None:
    base = tmp_path / "base.json"
    write_base(base)
    store = LexiconStore(tmp_path / "lexicon.db")

    result = store.initialize_from_lexicon(base)

    assert result["imported"] == 2
    assert set(result["domains"]) == {"房产", "公共事业与政府机构"}
    assert store.get_term("容积率")["review_status"] == "approved"
    assert store.get_term("容积率")["source_type"] == "base"
    assert store.get_term("容积率")["division_name"] == "房地产业"


def test_ingest_batch_updates_stats_and_real_confusions(tmp_path: Path) -> None:
    base = tmp_path / "base.json"
    write_base(base)
    store = LexiconStore(tmp_path / "lexicon.db")
    store.initialize_from_lexicon(base)
    records = [
        {
            "keyword": "容积率",
            "domain": "房产",
            "subdomain": "房地产开发经营",
            "reference_text": "项目采用较低的容积率。",
            "audio_path": "/audio/1.wav",
            "asr_text": "项目采用较低的融资率。",
        },
        {
            "keyword": "容积率",
            "domain": "房产",
            "subdomain": "房地产开发经营",
            "reference_text": "请核算容积率。",
            "audio_path": "/audio/2.wav",
            "asr_text": "请核算容积率。",
        },
    ]

    result = store.ingest_batch("batch-1", records)

    assert result["sample_count"] == 2
    term = store.get_term("容积率")
    assert term["asr_stats"]["sample_count"] == 2
    assert term["asr_stats"]["error_count"] == 1
    assert term["asr_stats"]["error_rate"] == 0.5
    assert term["asr_stats"]["confusions"]["融资率"] == 1
    with pytest.raises(ValueError, match="already exists"):
        store.ingest_batch("batch-1", records)


def test_new_term_requires_evidence_before_automatic_approval(tmp_path: Path) -> None:
    base = tmp_path / "base.json"
    write_base(base)
    store = LexiconStore(
        tmp_path / "lexicon.db",
        whitelist_domains=["gov.cn", "stats.gov.cn"],
        auto_approve_min_samples=2,
        auto_approve_min_score=0.8,
    )
    store.initialize_from_lexicon(base)
    records = [
        {
            "keyword": "保交房",
            "domain": "房产",
            "subdomain": "房地产开发经营",
            "reference_text": "推进保交房工作。",
            "audio_path": f"/audio/{index}.wav",
            "asr_text": "推进保交防工作。",
        }
        for index in range(2)
    ]

    store.ingest_batch("batch-new", records)

    term = store.get_term("保交房")
    assert term["review_status"] == "review_required"
    assert term["source_type"] == "dynamic"


def test_manual_approval_and_publish_create_all_artifacts(tmp_path: Path) -> None:
    base = tmp_path / "base.json"
    write_base(base)
    store = LexiconStore(tmp_path / "lexicon.db")
    store.initialize_from_lexicon(base)
    store.ingest_batch(
        "batch-1",
        [
            {
                "keyword": "容积率",
                "domain": "房产",
                "subdomain": "房地产开发经营",
                "reference_text": "核算容积率。",
                "audio_path": "/audio/1.wav",
                "asr_text": "核算融资率。",
            }
        ],
    )
    store.approve_term("容积率", reviewer="tester")

    release = store.publish(tmp_path / "releases", version="1.1.0")

    release_dir = Path(release["release_dir"])
    assert (release_dir / "lexicon.json").exists()
    assert (release_dir / "hotwords.json").exists()
    assert (release_dir / "correction_index.json").exists()
    assert (release_dir / "augmentation_tasks.jsonl").exists()
    assert (release_dir / "manifest.json").exists()
    correction = json.loads((release_dir / "correction_index.json").read_text(encoding="utf-8"))
    assert correction["confusable_index"]["融资率"][0]["term"] == "容积率"
    current = tmp_path / "releases" / "current"
    assert current.resolve() == release_dir.resolve()
