import json
from pathlib import Path

from fastapi.testclient import TestClient

from dynamic_lexicon.api import create_app


def test_health_and_batch_api(tmp_path: Path) -> None:
    base = tmp_path / "base.json"
    base.write_text(
        json.dumps(
            {
                "terms": [
                    {
                        "term": "容积率",
                        "domain": "房产",
                        "subdomain": "房地产开发经营",
                        "confusable_terms": ["融资率"],
                        "asr_weight": 0.92,
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    app = create_app(
        db_path=tmp_path / "lexicon.db",
        releases_dir=tmp_path / "releases",
        config={
            "whitelist_domains": ["gov.cn"],
            "auto_approve_min_samples": 10,
            "auto_approve_min_score": 0.8,
        },
    )
    client = TestClient(app)

    assert client.get("/health").json()["status"] == "ok"
    assert client.post("/admin/initialize", json={"lexicon_path": str(base)}).status_code == 200
    response = client.post(
        "/batches/batch-api",
        json={
            "records": [
                {
                    "keyword": "容积率",
                    "domain": "房产",
                    "subdomain": "房地产开发经营",
                    "reference_text": "核算容积率。",
                    "audio_path": "/audio/1.wav",
                    "asr_text": "核算融资率。",
                }
            ]
        },
    )
    assert response.status_code == 200
    assert response.json()["error_count"] == 1
    assert client.get("/terms/容积率", params={"domain": "房产"}).json()["asr_stats"][
        "error_count"
    ] == 1


def test_publish_and_current_artifact_api(tmp_path: Path) -> None:
    base = tmp_path / "base.json"
    base.write_text(
        json.dumps(
            {
                "terms": [
                    {
                        "term": "发改委",
                        "domain": "公共事业与政府机构",
                        "subdomain": "国家机构",
                        "confusable_terms": ["发改为"],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    app = create_app(tmp_path / "lexicon.db", tmp_path / "releases", config={})
    client = TestClient(app)
    client.post("/admin/initialize", json={"lexicon_path": str(base)})

    publish = client.post("/releases", json={"version": "1.0.0"})

    assert publish.status_code == 200
    artifact = client.get("/artifacts/current/hotwords.json")
    assert artifact.status_code == 200
    assert artifact.json()["hotwords"][0]["term"] == "发改委"
