from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .api import create_app, load_config
from .core import LexiconStore


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    records = []
    with Path(path).open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid JSON on line {line_number}: {exc}") from exc
    return records


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Dynamic ASR domain lexicon service")
    parser.add_argument("--db", default="runtime/dynamic_lexicon.db")
    parser.add_argument("--releases-dir", default="runtime/releases")
    parser.add_argument("--config", default="config/dynamic_lexicon.json")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init")
    init_parser.add_argument("--lexicon", required=True)

    ingest_parser = subparsers.add_parser("ingest")
    ingest_parser.add_argument("--batch-id", required=True)
    ingest_parser.add_argument("--input", required=True)

    list_parser = subparsers.add_parser("list")
    list_parser.add_argument("--status")
    list_parser.add_argument("--domain")
    list_parser.add_argument("--limit", type=int, default=100)

    for command in ("approve", "reject"):
        review_parser = subparsers.add_parser(command)
        review_parser.add_argument("--term", required=True)
        review_parser.add_argument("--domain")
        review_parser.add_argument("--reviewer", required=True)
        review_parser.add_argument("--note", default="")

    publish_parser = subparsers.add_parser("publish")
    publish_parser.add_argument("--version")

    rollback_parser = subparsers.add_parser("rollback")
    rollback_parser.add_argument("--version", required=True)

    serve_parser = subparsers.add_parser("serve")
    serve_parser.add_argument("--host", default="0.0.0.0")
    serve_parser.add_argument("--port", type=int, default=8000)
    serve_parser.add_argument("--workers", type=int, default=1)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = load_config(args.config) if Path(args.config).exists() else {}
    store = LexiconStore(
        args.db,
        whitelist_domains=settings.get("whitelist_domains", []),
        auto_approve_min_samples=int(settings.get("auto_approve_min_samples", 10)),
        auto_approve_min_score=float(settings.get("auto_approve_min_score", 0.8)),
    )
    if args.command == "serve":
        import uvicorn

        app = create_app(args.db, args.releases_dir, config=settings)
        uvicorn.run(app, host=args.host, port=args.port, workers=args.workers)
        return 0
    if args.command == "init":
        result = store.initialize_from_lexicon(args.lexicon)
    elif args.command == "ingest":
        result = store.ingest_batch(args.batch_id, read_jsonl(args.input))
    elif args.command == "list":
        result = {
            "terms": store.list_terms(
                status=args.status, domain=args.domain, limit=args.limit
            )
        }
    elif args.command == "approve":
        result = store.approve_term(
            args.term, domain=args.domain, reviewer=args.reviewer, note=args.note
        )
    elif args.command == "reject":
        result = store.reject_term(
            args.term, domain=args.domain, reviewer=args.reviewer, note=args.note
        )
    elif args.command == "publish":
        result = store.publish(args.releases_dir, version=args.version)
    elif args.command == "rollback":
        result = store.rollback(args.releases_dir, args.version)
    else:
        raise AssertionError(args.command)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
