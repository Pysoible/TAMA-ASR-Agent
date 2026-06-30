# Dynamic Domain Lexicon Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a deployable batch-driven dynamic ASR domain lexicon service.

**Architecture:** Store authoritative state in SQLite, expose it through a Python
core API plus FastAPI/CLI adapters, and publish immutable version directories.
The existing 2493-term JSON is imported as the approved base layer.

**Tech Stack:** Python 3.9, SQLite, FastAPI, Uvicorn, pytest

---

### Task 1: Core store and batch statistics

**Files:**
- Create: `dynamic_lexicon/core.py`
- Create: `tests/test_dynamic_lexicon.py`

- [ ] Write failing tests for base import, batch ingestion, duplicate batch rejection,
  ASR statistics, confusion extraction, and candidate state.
- [ ] Run `pytest tests/test_dynamic_lexicon.py -q` and confirm missing-module failure.
- [ ] Implement schema initialization, base import, normalization, alignment, and batch ingestion.
- [ ] Run the focused test and confirm it passes.

### Task 2: Verification, approval, and publication

**Files:**
- Modify: `dynamic_lexicon/core.py`
- Modify: `tests/test_dynamic_lexicon.py`

- [ ] Write failing tests for whitelist verification, manual approval, and release artifacts.
- [ ] Run focused tests and confirm behavioral failures.
- [ ] Implement conservative evidence verification, review operations, dynamic weights,
  immutable releases, current pointer updates, and rollback.
- [ ] Run focused tests and confirm they pass.

### Task 3: CLI and HTTP service

**Files:**
- Create: `dynamic_lexicon/cli.py`
- Create: `dynamic_lexicon/api.py`
- Create: `dynamic_lexicon/__init__.py`
- Create: `tests/test_dynamic_lexicon_api.py`
- Modify: `requirements.txt`

- [ ] Write failing API/CLI tests.
- [ ] Implement init, ingest, list, approve, reject, publish, rollback, and serve commands.
- [ ] Implement health, terms, batches, candidates, review, publish, and artifact endpoints.
- [ ] Run API/CLI tests and full regression suite.

### Task 4: Deployment and real-data verification

**Files:**
- Create: `deploy/Dockerfile`
- Create: `deploy/docker-compose.yml`
- Create: `config/dynamic_lexicon.json`
- Create: `examples/asr_batch.jsonl`
- Create: `DYNAMIC_LEXICON_DEPLOYMENT.md`

- [ ] Add server configuration, container deployment, input example, and operator commands.
- [ ] Initialize a temporary database from the supplied 2493-term JSON.
- [ ] Ingest the example batch and publish a release.
- [ ] Verify artifact counts, correction mapping, hotwords, augmentation tasks, API health,
  and the full pytest suite.
