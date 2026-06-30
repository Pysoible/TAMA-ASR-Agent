from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .core import LexiconStore


class InitializeRequest(BaseModel):
    lexicon_path: str


class BatchRecord(BaseModel):
    keyword: str
    domain: str
    subdomain: str = ""
    reference_text: str
    audio_path: str = ""
    asr_text: str
    source_urls: list[str] = Field(default_factory=list)
    source_evidence: str = ""


class BatchRequest(BaseModel):
    records: list[BatchRecord]


class ReviewRequest(BaseModel):
    reviewer: str
    note: str = ""
    domain: Optional[str] = None


class PublishRequest(BaseModel):
    version: Optional[str] = None


def load_config(path: Optional[str | Path]) -> dict[str, Any]:
    if not path:
        return {}
    return json.loads(Path(path).read_text(encoding="utf-8"))


def create_app(
    db_path: str | Path = "runtime/dynamic_lexicon.db",
    releases_dir: str | Path = "runtime/releases",
    *,
    config: dict[str, Any] | None = None,
) -> FastAPI:
    settings = config or {}
    store = LexiconStore(
        db_path,
        whitelist_domains=settings.get("whitelist_domains", []),
        auto_approve_min_samples=int(settings.get("auto_approve_min_samples", 10)),
        auto_approve_min_score=float(settings.get("auto_approve_min_score", 0.8)),
    )
    release_root = Path(releases_dir)
    app = FastAPI(title="Dynamic ASR Domain Lexicon", version="1.0.0")
    app.state.store = store
    app.state.releases_dir = release_root

    def translate_error(exc: Exception) -> HTTPException:
        if isinstance(exc, KeyError):
            return HTTPException(status_code=404, detail=str(exc).strip("'"))
        if "already exists" in str(exc):
            return HTTPException(status_code=409, detail=str(exc))
        return HTTPException(status_code=400, detail=str(exc))

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "database": str(Path(store.db_path).resolve()),
            "allowed_domains": sorted(store.allowed_domains()),
        }

    @app.post("/admin/initialize")
    def initialize(request: InitializeRequest) -> dict[str, Any]:
        try:
            return store.initialize_from_lexicon(request.lexicon_path)
        except Exception as exc:
            raise translate_error(exc) from exc

    @app.post("/batches/{batch_id}")
    def ingest_batch(batch_id: str, request: BatchRequest) -> dict[str, Any]:
        try:
            return store.ingest_batch(
                batch_id, [record.model_dump() for record in request.records]
            )
        except Exception as exc:
            raise translate_error(exc) from exc

    @app.get("/terms")
    def list_terms(
        status: Optional[str] = None,
        domain: Optional[str] = None,
        limit: int = Query(100, ge=1, le=10_000),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        terms = store.list_terms(status=status, domain=domain, limit=limit, offset=offset)
        return {"count": len(terms), "terms": terms}

    @app.get("/terms/{term}")
    def get_term(term: str, domain: Optional[str] = None) -> dict[str, Any]:
        try:
            return store.get_term(term, domain)
        except Exception as exc:
            raise translate_error(exc) from exc

    @app.post("/terms/{term}/approve")
    def approve(term: str, request: ReviewRequest) -> dict[str, Any]:
        try:
            return store.approve_term(
                term, domain=request.domain, reviewer=request.reviewer, note=request.note
            )
        except Exception as exc:
            raise translate_error(exc) from exc

    @app.post("/terms/{term}/reject")
    def reject(term: str, request: ReviewRequest) -> dict[str, Any]:
        try:
            return store.reject_term(
                term, domain=request.domain, reviewer=request.reviewer, note=request.note
            )
        except Exception as exc:
            raise translate_error(exc) from exc

    @app.post("/releases")
    def publish(request: PublishRequest) -> dict[str, Any]:
        try:
            return store.publish(release_root, version=request.version)
        except Exception as exc:
            raise translate_error(exc) from exc

    @app.post("/releases/{version}/rollback")
    def rollback(version: str) -> dict[str, Any]:
        try:
            return store.rollback(release_root, version)
        except Exception as exc:
            raise translate_error(exc) from exc

    @app.get("/artifacts/current/{artifact_name}")
    def current_artifact(artifact_name: str):
        allowed = {
            "lexicon.json",
            "hotwords.json",
            "correction_index.json",
            "augmentation_tasks.jsonl",
            "manifest.json",
        }
        if artifact_name not in allowed:
            raise HTTPException(status_code=404, detail="unknown artifact")
        path = release_root / "current" / artifact_name
        if not path.exists():
            raise HTTPException(status_code=404, detail="no published artifact")
        media_type = (
            "application/x-ndjson"
            if artifact_name.endswith(".jsonl")
            else "application/json"
        )
        return FileResponse(path, media_type=media_type)

    return app
