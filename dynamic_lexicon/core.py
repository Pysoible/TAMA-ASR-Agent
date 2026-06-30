from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

from pypinyin import lazy_pinyin

from scripts.build_clean_domain_term_error_samples import aligned_wrong_span


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def normalize_text(text: str) -> str:
    chars: list[str] = []
    for ch in str(text):
        for normalized in unicodedata.normalize("NFKC", ch).lower():
            category = unicodedata.category(normalized)
            if not normalized.isspace() and category[0] not in {"P", "Z"}:
                chars.append(normalized)
    return "".join(chars)


def stable_id(term: str, domain: str, subdomain: str) -> str:
    raw = "\u241f".join((term, domain, subdomain)).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:16]


def json_load(value: str | None, default: Any) -> Any:
    return json.loads(value) if value else default


class LexiconStore:
    def __init__(
        self,
        db_path: str | Path,
        *,
        whitelist_domains: Iterable[str] = (),
        auto_approve_min_samples: int = 10,
        auto_approve_min_score: float = 0.8,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.whitelist_domains = tuple(str(item).lower().lstrip(".") for item in whitelist_domains)
        self.auto_approve_min_samples = auto_approve_min_samples
        self.auto_approve_min_score = auto_approve_min_score
        self._create_schema()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        return connection

    def _create_schema(self) -> None:
        with self.connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS terms (
                    term_id TEXT PRIMARY KEY,
                    term TEXT NOT NULL,
                    normalized TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    subdomain TEXT NOT NULL DEFAULT '',
                    aliases_json TEXT NOT NULL DEFAULT '[]',
                    confusable_terms_json TEXT NOT NULL DEFAULT '[]',
                    priority TEXT NOT NULL DEFAULT 'high',
                    base_weight REAL NOT NULL DEFAULT 0.8,
                    review_status TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    verification_status TEXT NOT NULL DEFAULT 'unverified',
                    verification_score REAL NOT NULL DEFAULT 0,
                    extra_json TEXT NOT NULL DEFAULT '{}',
                    sample_count INTEGER NOT NULL DEFAULT 0,
                    correct_count INTEGER NOT NULL DEFAULT 0,
                    error_count INTEGER NOT NULL DEFAULT 0,
                    confusions_json TEXT NOT NULL DEFAULT '{}',
                    last_evaluated_batch TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(normalized, domain)
                );
                CREATE TABLE IF NOT EXISTS batches (
                    batch_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    sample_count INTEGER NOT NULL,
                    summary_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS observations (
                    observation_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    batch_id TEXT NOT NULL REFERENCES batches(batch_id),
                    term_id TEXT NOT NULL REFERENCES terms(term_id),
                    reference_text TEXT NOT NULL,
                    asr_text TEXT NOT NULL,
                    audio_path TEXT NOT NULL DEFAULT '',
                    is_correct INTEGER NOT NULL,
                    wrong_span TEXT NOT NULL DEFAULT '',
                    source_urls_json TEXT NOT NULL DEFAULT '[]'
                );
                CREATE TABLE IF NOT EXISTS evidence (
                    evidence_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    term_id TEXT NOT NULL REFERENCES terms(term_id),
                    source_url TEXT NOT NULL,
                    evidence_text TEXT NOT NULL DEFAULT '',
                    is_whitelisted INTEGER NOT NULL,
                    term_present INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(term_id, source_url, evidence_text)
                );
                CREATE TABLE IF NOT EXISTS reviews (
                    review_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    term_id TEXT NOT NULL REFERENCES terms(term_id),
                    action TEXT NOT NULL,
                    reviewer TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS releases (
                    version TEXT PRIMARY KEY,
                    release_dir TEXT NOT NULL,
                    manifest_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_terms_status ON terms(review_status);
                CREATE INDEX IF NOT EXISTS idx_terms_domain ON terms(domain, subdomain);
                CREATE INDEX IF NOT EXISTS idx_observations_batch ON observations(batch_id);
                """
            )
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(terms)").fetchall()
            }
            if "extra_json" not in columns:
                connection.execute(
                    "ALTER TABLE terms ADD COLUMN extra_json TEXT NOT NULL DEFAULT '{}'"
                )

    def initialize_from_lexicon(self, lexicon_path: str | Path) -> dict[str, Any]:
        payload = json.loads(Path(lexicon_path).read_text(encoding="utf-8"))
        terms = payload if isinstance(payload, list) else payload.get("terms", [])
        if not isinstance(terms, list):
            raise ValueError("lexicon must be a list or contain a top-level terms list")
        timestamp = now_iso()
        imported = 0
        domains: set[str] = set()
        with self.connect() as connection:
            for item in terms:
                term = str(item.get("term", "")).strip()
                domain = str(item.get("domain", "")).strip()
                subdomain = str(item.get("subdomain", "")).strip()
                normalized = normalize_text(term)
                if not normalized or not domain:
                    continue
                domains.add(domain)
                term_id = str(item.get("term_id") or stable_id(term, domain, subdomain))
                managed_fields = {
                    "term_id",
                    "term",
                    "domain",
                    "subdomain",
                    "aliases",
                    "confusable_terms",
                    "priority",
                    "asr_weight",
                    "review_status",
                    "pinyin",
                    "hierarchy_path",
                }
                extra = {key: value for key, value in item.items() if key not in managed_fields}
                connection.execute(
                    """
                    INSERT INTO terms (
                        term_id, term, normalized, domain, subdomain, aliases_json,
                        confusable_terms_json, priority, base_weight, review_status,
                        source_type, verification_status, verification_score, extra_json,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'approved', 'base',
                              'inherited_approved', 1.0, ?, ?, ?)
                    ON CONFLICT(normalized, domain) DO UPDATE SET
                        aliases_json=excluded.aliases_json,
                        confusable_terms_json=excluded.confusable_terms_json,
                        priority=excluded.priority,
                        base_weight=excluded.base_weight,
                        extra_json=excluded.extra_json,
                        review_status='approved',
                        source_type='base',
                        verification_status='inherited_approved',
                        verification_score=1.0,
                        updated_at=excluded.updated_at
                    """,
                    (
                        term_id,
                        term,
                        normalized,
                        domain,
                        subdomain,
                        json.dumps(item.get("aliases", []), ensure_ascii=False),
                        json.dumps(item.get("confusable_terms", []), ensure_ascii=False),
                        str(item.get("priority", "high")),
                        float(item.get("asr_weight", 0.8)),
                        json.dumps(extra, ensure_ascii=False),
                        timestamp,
                        timestamp,
                    ),
                )
                imported += 1
            connection.execute(
                "INSERT OR REPLACE INTO metadata(key, value) VALUES('allowed_domains', ?)",
                (json.dumps(sorted(domains), ensure_ascii=False),),
            )
            connection.execute(
                "INSERT OR REPLACE INTO metadata(key, value) VALUES('base_lexicon', ?)",
                (str(Path(lexicon_path).resolve()),),
            )
        return {"imported": imported, "domains": sorted(domains)}

    def allowed_domains(self) -> set[str]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT value FROM metadata WHERE key='allowed_domains'"
            ).fetchone()
        return set(json_load(row["value"] if row else None, []))

    def _term_row(self, connection: sqlite3.Connection, term: str, domain: str | None = None):
        normalized = normalize_text(term)
        if domain:
            return connection.execute(
                "SELECT * FROM terms WHERE normalized=? AND domain=?",
                (normalized, domain),
            ).fetchone()
        rows = connection.execute(
            "SELECT * FROM terms WHERE normalized=? ORDER BY review_status='approved' DESC",
            (normalized,),
        ).fetchall()
        if len(rows) > 1:
            raise ValueError(f"term {term!r} exists in multiple domains; provide domain")
        return rows[0] if rows else None

    def get_term(self, term: str, domain: str | None = None) -> dict[str, Any]:
        with self.connect() as connection:
            row = self._term_row(connection, term, domain)
            if not row:
                raise KeyError(term)
            return self._serialize_term(row)

    def list_terms(
        self,
        *,
        status: str | None = None,
        domain: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        values: list[Any] = []
        if status:
            clauses.append("review_status=?")
            values.append(status)
        if domain:
            clauses.append("domain=?")
            values.append(domain)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        values.extend((limit, offset))
        with self.connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM terms {where} ORDER BY domain, subdomain, term LIMIT ? OFFSET ?",
                values,
            ).fetchall()
        return [self._serialize_term(row) for row in rows]

    def ingest_batch(self, batch_id: str, records: Iterable[dict[str, Any]]) -> dict[str, Any]:
        items = list(records)
        if not batch_id.strip():
            raise ValueError("batch_id is required")
        if not items:
            raise ValueError("batch must contain at least one record")
        allowed = self.allowed_domains()
        required = {"keyword", "domain", "reference_text", "asr_text"}
        for index, item in enumerate(items, start=1):
            missing = sorted(key for key in required if not str(item.get(key, "")).strip())
            if missing:
                raise ValueError(f"record {index} missing fields: {', '.join(missing)}")
            if item["domain"] not in allowed:
                raise ValueError(f"record {index} uses unsupported domain: {item['domain']}")
            if normalize_text(item["keyword"]) not in normalize_text(item["reference_text"]):
                raise ValueError(f"record {index} reference_text does not contain keyword")

        timestamp = now_iso()
        correct_count = 0
        error_count = 0
        touched: set[str] = set()
        with self.connect() as connection:
            if connection.execute(
                "SELECT 1 FROM batches WHERE batch_id=?", (batch_id,)
            ).fetchone():
                raise ValueError(f"batch {batch_id!r} already exists")
            connection.execute(
                "INSERT INTO batches(batch_id, created_at, sample_count, summary_json) VALUES(?, ?, ?, '{}')",
                (batch_id, timestamp, len(items)),
            )
            for item in items:
                keyword = str(item["keyword"]).strip()
                domain = str(item["domain"]).strip()
                subdomain = str(item.get("subdomain", "")).strip()
                row = self._term_row(connection, keyword, domain)
                if not row:
                    term_id = stable_id(keyword, domain, subdomain)
                    connection.execute(
                        """
                        INSERT INTO terms (
                            term_id, term, normalized, domain, subdomain, aliases_json,
                            confusable_terms_json, priority, base_weight, review_status,
                            source_type, verification_status, extra_json, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, '[]', '[]', 'high', 0.8,
                                  'review_required', 'dynamic', 'unverified', '{}', ?, ?)
                        """,
                        (
                            term_id,
                            keyword,
                            normalize_text(keyword),
                            domain,
                            subdomain,
                            timestamp,
                            timestamp,
                        ),
                    )
                    row = self._term_row(connection, keyword, domain)
                term_id = row["term_id"]
                touched.add(term_id)

                reference_norm = normalize_text(item["reference_text"])
                asr_norm = normalize_text(item["asr_text"])
                keyword_norm = normalize_text(keyword)
                is_correct = keyword_norm in asr_norm
                wrong_span = ""
                if is_correct:
                    correct_count += 1
                else:
                    error_count += 1
                    start = reference_norm.index(keyword_norm)
                    wrong_span = aligned_wrong_span(
                        reference_norm, asr_norm, start, start + len(keyword_norm)
                    )
                    if wrong_span == keyword_norm:
                        wrong_span = ""

                source_urls = [str(url) for url in item.get("source_urls", []) if str(url)]
                evidence_text = str(item.get("source_evidence", ""))
                for source_url in source_urls:
                    self._insert_evidence(
                        connection, term_id, keyword, source_url, evidence_text, timestamp
                    )
                connection.execute(
                    """
                    INSERT INTO observations (
                        batch_id, term_id, reference_text, asr_text, audio_path,
                        is_correct, wrong_span, source_urls_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        batch_id,
                        term_id,
                        str(item["reference_text"]),
                        str(item["asr_text"]),
                        str(item.get("audio_path", "")),
                        int(is_correct),
                        wrong_span,
                        json.dumps(source_urls, ensure_ascii=False),
                    ),
                )

            for term_id in touched:
                self._refresh_term_stats(connection, term_id, batch_id, timestamp)

            summary = {
                "batch_id": batch_id,
                "sample_count": len(items),
                "correct_count": correct_count,
                "error_count": error_count,
                "term_count": len(touched),
            }
            connection.execute(
                "UPDATE batches SET summary_json=? WHERE batch_id=?",
                (json.dumps(summary, ensure_ascii=False), batch_id),
            )
        return summary

    def _insert_evidence(
        self,
        connection: sqlite3.Connection,
        term_id: str,
        term: str,
        source_url: str,
        evidence_text: str,
        timestamp: str,
    ) -> None:
        hostname = (urlparse(source_url).hostname or "").lower()
        whitelisted = any(
            hostname == allowed or hostname.endswith("." + allowed)
            for allowed in self.whitelist_domains
        )
        term_present = normalize_text(term) in normalize_text(evidence_text)
        connection.execute(
            """
            INSERT OR IGNORE INTO evidence (
                term_id, source_url, evidence_text, is_whitelisted, term_present, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (term_id, source_url, evidence_text, int(whitelisted), int(term_present), timestamp),
        )

    def _refresh_term_stats(
        self,
        connection: sqlite3.Connection,
        term_id: str,
        batch_id: str,
        timestamp: str,
    ) -> None:
        stats = connection.execute(
            """
            SELECT COUNT(*) AS sample_count,
                   SUM(is_correct) AS correct_count,
                   SUM(CASE WHEN is_correct=0 THEN 1 ELSE 0 END) AS error_count
            FROM observations WHERE term_id=?
            """,
            (term_id,),
        ).fetchone()
        confusion_rows = connection.execute(
            """
            SELECT wrong_span, COUNT(*) AS count
            FROM observations
            WHERE term_id=? AND is_correct=0 AND wrong_span!=''
            GROUP BY wrong_span ORDER BY count DESC, wrong_span
            """,
            (term_id,),
        ).fetchall()
        confusions = {row["wrong_span"]: row["count"] for row in confusion_rows}
        evidence_stats = connection.execute(
            """
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN is_whitelisted=1 AND term_present=1 THEN 1 ELSE 0 END) AS verified
            FROM evidence WHERE term_id=?
            """,
            (term_id,),
        ).fetchone()
        verified = int(evidence_stats["verified"] or 0)
        verification_status = "verified" if verified else "unverified"
        verification_score = min(1.0, 0.7 + 0.15 * verified) if verified else 0.0
        sample_count = int(stats["sample_count"] or 0)
        error_count = int(stats["error_count"] or 0)
        error_rate = error_count / sample_count if sample_count else 0.0
        score = min(
            1.0,
            0.55 * verification_score
            + 0.25 * min(1.0, sample_count / max(1, self.auto_approve_min_samples))
            + 0.20 * min(1.0, error_rate / 0.2 if error_rate else 0.0),
        )
        current = connection.execute(
            "SELECT source_type, review_status FROM terms WHERE term_id=?", (term_id,)
        ).fetchone()
        review_status = current["review_status"]
        if current["source_type"] == "dynamic" and review_status not in {"approved", "rejected"}:
            if (
                verified
                and sample_count >= self.auto_approve_min_samples
                and score >= self.auto_approve_min_score
            ):
                review_status = "approved"
            elif verified:
                review_status = "verified_candidate"
            else:
                review_status = "review_required"
        connection.execute(
            """
            UPDATE terms SET sample_count=?, correct_count=?, error_count=?,
                confusions_json=?, last_evaluated_batch=?, verification_status=?,
                verification_score=?, review_status=?, updated_at=?
            WHERE term_id=?
            """,
            (
                sample_count,
                int(stats["correct_count"] or 0),
                error_count,
                json.dumps(confusions, ensure_ascii=False),
                batch_id,
                verification_status,
                round(score, 4),
                review_status,
                timestamp,
                term_id,
            ),
        )

    def approve_term(
        self, term: str, *, domain: str | None = None, reviewer: str, note: str = ""
    ) -> dict[str, Any]:
        return self._review_term(term, domain, "approved", reviewer, note)

    def reject_term(
        self, term: str, *, domain: str | None = None, reviewer: str, note: str = ""
    ) -> dict[str, Any]:
        return self._review_term(term, domain, "rejected", reviewer, note)

    def _review_term(
        self, term: str, domain: str | None, action: str, reviewer: str, note: str
    ) -> dict[str, Any]:
        if not reviewer.strip():
            raise ValueError("reviewer is required")
        timestamp = now_iso()
        with self.connect() as connection:
            row = self._term_row(connection, term, domain)
            if not row:
                raise KeyError(term)
            connection.execute(
                "UPDATE terms SET review_status=?, updated_at=? WHERE term_id=?",
                (action, timestamp, row["term_id"]),
            )
            connection.execute(
                """
                INSERT INTO reviews(term_id, action, reviewer, note, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (row["term_id"], action, reviewer, note, timestamp),
            )
            updated = connection.execute(
                "SELECT * FROM terms WHERE term_id=?", (row["term_id"],)
            ).fetchone()
        return self._serialize_term(updated)

    def publish(self, releases_dir: str | Path, *, version: str | None = None) -> dict[str, Any]:
        root = Path(releases_dir)
        root.mkdir(parents=True, exist_ok=True)
        version = version or dt.datetime.now(dt.timezone.utc).strftime("%Y.%m.%d.%H%M%S")
        release_dir = root / f"v{version}"
        if release_dir.exists():
            raise ValueError(f"release {version!r} already exists")
        temp_dir = root / f".v{version}.tmp"
        if temp_dir.exists():
            raise ValueError(f"temporary release path already exists: {temp_dir}")
        temp_dir.mkdir()
        try:
            terms = self.list_terms(status="approved", limit=1_000_000)
            lexicon_payload = {
                "metadata": {
                    "schema_version": "2.0",
                    "version": version,
                    "generated_at": now_iso(),
                    "term_count": len(terms),
                    "domain_counts": dict(Counter(item["domain"] for item in terms)),
                },
                "terms": terms,
            }
            self._write_json(temp_dir / "lexicon.json", lexicon_payload)

            hotwords = [
                {
                    "term_id": item["term_id"],
                    "term": item["term"],
                    "domain": item["domain"],
                    "subdomain": item["subdomain"],
                    "weight": item["dynamic_weight"],
                }
                for item in terms
            ]
            self._write_json(
                temp_dir / "hotwords.json",
                {"metadata": {"version": version, "term_count": len(hotwords)}, "hotwords": hotwords},
            )

            confusable_index: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for item in terms:
                confusions = set(item["confusable_terms"]) | set(
                    item["asr_stats"]["confusions"].keys()
                )
                for wrong in sorted(confusions):
                    wrong_norm = normalize_text(wrong)
                    if not wrong_norm or wrong_norm == normalize_text(item["term"]):
                        continue
                    confusable_index[wrong_norm].append(
                        {
                            "term_id": item["term_id"],
                            "term": item["term"],
                            "domain": item["domain"],
                            "subdomain": item["subdomain"],
                            "weight": item["dynamic_weight"],
                        }
                    )
            self._write_json(
                temp_dir / "correction_index.json",
                {
                    "metadata": {
                        "version": version,
                        "confusable_key_count": len(confusable_index),
                    },
                    "confusable_index": confusable_index,
                },
            )

            augmentation = [
                {
                    "term_id": item["term_id"],
                    "term": item["term"],
                    "domain": item["domain"],
                    "subdomain": item["subdomain"],
                    "error_rate": item["asr_stats"]["error_rate"],
                    "sample_count": item["asr_stats"]["sample_count"],
                    "confusions": item["asr_stats"]["confusions"],
                    "priority": item["usage"]["augmentation_priority"],
                    "requested_sentences": max(
                        5, min(50, round(10 + 40 * item["asr_stats"]["error_rate"]))
                    ),
                }
                for item in terms
                if item["asr_stats"]["error_count"] > 0
            ]
            with (temp_dir / "augmentation_tasks.jsonl").open("w", encoding="utf-8") as output:
                for item in sorted(augmentation, key=lambda row: -row["priority"]):
                    output.write(json.dumps(item, ensure_ascii=False) + "\n")

            checksums = {}
            for name in (
                "lexicon.json",
                "hotwords.json",
                "correction_index.json",
                "augmentation_tasks.jsonl",
            ):
                checksums[name] = hashlib.sha256((temp_dir / name).read_bytes()).hexdigest()
            manifest = {
                "version": version,
                "created_at": now_iso(),
                "term_count": len(terms),
                "hotword_count": len(hotwords),
                "confusable_key_count": len(confusable_index),
                "augmentation_task_count": len(augmentation),
                "checksums": checksums,
            }
            self._write_json(temp_dir / "manifest.json", manifest)
            temp_dir.rename(release_dir)
            self._switch_current(root, release_dir)
            with self.connect() as connection:
                connection.execute(
                    """
                    INSERT INTO releases(version, release_dir, manifest_json, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        version,
                        str(release_dir.resolve()),
                        json.dumps(manifest, ensure_ascii=False),
                        manifest["created_at"],
                    ),
                )
            return manifest | {"release_dir": str(release_dir.resolve())}
        except Exception:
            if temp_dir.exists():
                for child in temp_dir.iterdir():
                    child.unlink()
                temp_dir.rmdir()
            raise

    def rollback(self, releases_dir: str | Path, version: str) -> dict[str, Any]:
        root = Path(releases_dir)
        release_dir = root / f"v{version}"
        manifest_path = release_dir / "manifest.json"
        if not manifest_path.exists():
            raise KeyError(version)
        self._switch_current(root, release_dir)
        return json.loads(manifest_path.read_text(encoding="utf-8")) | {
            "release_dir": str(release_dir.resolve())
        }

    @staticmethod
    def _switch_current(root: Path, release_dir: Path) -> None:
        current = root / "current"
        next_link = root / ".current.next"
        if next_link.exists() or next_link.is_symlink():
            next_link.unlink()
        next_link.symlink_to(release_dir.name, target_is_directory=True)
        os.replace(next_link, current)

    @staticmethod
    def _write_json(path: Path, payload: Any) -> None:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    @staticmethod
    def _serialize_term(row: sqlite3.Row) -> dict[str, Any]:
        sample_count = int(row["sample_count"])
        error_count = int(row["error_count"])
        error_rate = error_count / sample_count if sample_count else 0.0
        base_weight = float(row["base_weight"])
        confidence = min(1.0, sample_count / 20)
        dynamic_weight = min(1.0, max(0.5, base_weight + 0.08 * error_rate * confidence))
        return {
            **json_load(row["extra_json"], {}),
            "term_id": row["term_id"],
            "term": row["term"],
            "domain": row["domain"],
            "subdomain": row["subdomain"],
            "hierarchy_path": f"{row['domain']} > {row['subdomain']}".rstrip(" >"),
            "aliases": json_load(row["aliases_json"], []),
            "pinyin": " ".join(lazy_pinyin(row["term"], errors="default")),
            "confusable_terms": json_load(row["confusable_terms_json"], []),
            "priority": row["priority"],
            "asr_weight": base_weight,
            "dynamic_weight": round(dynamic_weight, 4),
            "review_status": row["review_status"],
            "source_type": row["source_type"],
            "verification": {
                "status": row["verification_status"],
                "score": float(row["verification_score"]),
            },
            "asr_stats": {
                "sample_count": sample_count,
                "correct_count": int(row["correct_count"]),
                "error_count": error_count,
                "error_rate": round(error_rate, 4),
                "confusions": json_load(row["confusions_json"], {}),
                "last_evaluated_batch": row["last_evaluated_batch"],
            },
            "usage": {
                "hotword_enabled": row["review_status"] == "approved",
                "correction_enabled": row["review_status"] == "approved",
                "augmentation_priority": round(error_rate * (0.5 + 0.5 * confidence), 4),
            },
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
