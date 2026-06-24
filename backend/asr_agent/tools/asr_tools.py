"""ASR domain-term tools — thin wrappers around the existing ASR_domainterms code.

The agent exposes exactly two capabilities, both implemented here:

  1. update_dictionary       -> 动态更新领域词库
        modes: stats | ingest | generate
        backed by domain_terms.pipeline.ingest (启发式 -> DeepSeek 三关判别 -> 入库)
        and the generation sources (claude_generate / web_miner).

  2. recognize_and_correct   -> 根据领域词库识别并替换成合适的字
        backed by context_retrieval.EntityRetriever (近音检索 top-k) +
        a text second-pass correction call (DeepSeek, build_pass2-style soft prompt).
        The *audio* two-pass (vLLM + Qwen) only runs on the GPU server; locally we
        operate on a rough/ASR transcription text.

These wrappers never import heavy ASR/vLLM deps. They add the ASR_domainterms repo to
sys.path on first use and import only the light modules (domain_terms, pypinyin).
"""
from __future__ import annotations

import os
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

DEFAULT_DOMAINTERMS_ROOT = "/Users/panyibo/ASR_domainterms"


def _domainterms_root() -> Path:
    return Path(os.getenv("ASR_DOMAINTERMS_ROOT", DEFAULT_DOMAINTERMS_ROOT)).expanduser().resolve()


def _ensure_importable() -> None:
    """Put the ASR_domainterms repo on sys.path and load its .env (DEEPSEEK_API_KEY)."""
    root = _domainterms_root()
    if not root.exists():
        raise RuntimeError(
            f"ASR_domainterms 仓库不存在: {root}。设置环境变量 ASR_DOMAINTERMS_ROOT 指向正确路径。"
        )
    root_str = str(root)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    _load_env(root / ".env")


def _load_env(env_path: Path) -> None:
    if not env_path.exists():
        return
    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv(env_path)
        return
    except Exception:
        pass
    # Minimal fallback parser so the key loads even without python-dotenv.
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


# ---------------------------------------------------------------------------
# dictionary access
# ---------------------------------------------------------------------------
def _load_dictionary():
    _ensure_importable()
    from domain_terms import dictionary  # noqa: WPS433

    return dictionary.Dictionary()


def dictionary_stats() -> dict[str, Any]:
    """Compact stats for the bootstrap panel and the `stats` tool mode."""
    try:
        dic = _load_dictionary()
    except Exception as exc:  # surface as a soft error, never crash the server
        return {"ok": False, "error": str(exc)}
    counts: dict[str, int] = {}
    for t in dic.terms:
        counts[t.get("domain", "")] = counts.get(t.get("domain", ""), 0) + 1
    return {
        "ok": True,
        "dict_size": len(dic.terms),
        "domain_counts": counts,
        "dict_path": str(getattr(dic, "path", "")),
    }


def list_domain_terms(domain: str, q: str = "", limit: int = 1000, offset: int = 0) -> dict[str, Any]:
    """Return the actual terms in one domain (for the domain-detail view)."""
    try:
        dic = _load_dictionary()
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    q = (q or "").strip().lower()
    rows = []
    for t in dic.terms:
        if t.get("domain") != domain:
            continue
        if q:
            hay = (t.get("term", "") + " " + t.get("pinyin", "") + " " + " ".join(t.get("confusable_terms", []))).lower()
            if q not in hay:
                continue
        rows.append({
            "term": t.get("term", ""),
            "subdomain": t.get("subdomain", ""),
            "pinyin": t.get("pinyin", ""),
            "confusable_terms": t.get("confusable_terms", []),
            "priority": t.get("priority", ""),
            "review_status": t.get("review_status", ""),
            "final_score": (t.get("auto_meta") or {}).get("final_score"),
        })
    rows.sort(key=lambda r: ((r["final_score"] is None), -(r["final_score"] or 0), r["term"]))
    total = len(rows)
    return {"ok": True, "domain": domain, "total": total, "terms": rows[offset:offset + limit]}


# ---------------------------------------------------------------------------
# Document mining: extract -> review (concurrent judge, no writes) -> commit
# ---------------------------------------------------------------------------
IMAGE_EXTS = {"png", "jpg", "jpeg", "bmp", "webp", "tif", "tiff", "gif"}
TEXT_EXTS = {"txt", "md", "markdown", "csv", "tsv", "log", "json", "rtf", ""}
_OCR_ENGINE: Any = None


def extract_text_from_upload(filename: str, content: bytes) -> str:
    """Plain text from an uploaded document.

    Supported: .txt/.md/.csv… (decode), .pdf (pypdf), .docx (python-docx),
    images .png/.jpg/… (OCR via RapidOCR). .doc returns a clear error.
    """
    name = (filename or "").lower()
    ext = name.rsplit(".", 1)[-1] if "." in name else ""

    if ext == "pdf":
        import io

        from pypdf import PdfReader  # noqa: WPS433

        reader = PdfReader(io.BytesIO(content))
        text = "\n".join((page.extract_text() or "") for page in reader.pages)
        if not text.strip():
            raise RuntimeError("PDF 没抽到文字（可能是扫描件/图片型 PDF）。可把页面导出成图片再上传走 OCR。")
        return text

    if ext == "docx":
        return _extract_docx(content)

    if ext == "doc":
        raise RuntimeError("暂不支持旧版 .doc，请另存为 .docx 再上传。")

    if ext in IMAGE_EXTS:
        return _ocr_image(content)

    # text-like fallback (also covers unknown extensions)
    for enc in ("utf-8", "gb18030", "latin-1"):
        try:
            return content.decode(enc)
        except UnicodeDecodeError:
            continue
    return content.decode("utf-8", "ignore")


def _extract_docx(content: bytes) -> str:
    import io

    from docx import Document  # noqa: WPS433

    doc = Document(io.BytesIO(content))
    parts = [p.text for p in doc.paragraphs if p.text and p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text and c.text.strip()]
            if cells:
                parts.append(" ".join(cells))
    return "\n".join(parts)


def _ocr_engine():
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR  # noqa: WPS433

        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def _ocr_image(content: bytes) -> str:
    try:
        import cv2  # noqa: WPS433
        import numpy as np  # noqa: WPS433

        engine = _ocr_engine()
    except Exception as exc:
        raise RuntimeError(f"未安装 OCR 依赖(rapidocr-onnxruntime)：{exc}") from exc
    arr = cv2.imdecode(np.frombuffer(content, np.uint8), cv2.IMREAD_COLOR)
    if arr is None:
        raise RuntimeError("无法解码图片，请确认是有效的 jpg/png 等格式。")
    result, _ = engine(arr)
    if not result:
        return ""
    return "\n".join(line[1] for line in result)


_EXTRACT_SYSTEM = (
    "你是领域术语抽取器。从给定文本里挑出**中文专业术语/领域词**，目标是『属于这10个行业领域、"
    "且语音识别(ASR)可能识别错』的词：制造行业、公共事业与政府机构、房产、金融行业、能源、路建、建筑、"
    "建材、资源与重工业、商贸与零售行业。规则：①每个词 2-8 个汉字；②去掉太常见的通用词(如 公司/管理/工作)"
    "和纯数字/英文/人名/公司名/地名；③偏向生僻、近音易混、行业黑话的词；④只输出 JSON 数组，形如 "
    '["坍落度","稀浆封层"]，不要任何解释。'
)


def extract_candidates_from_text(text: str, max_terms: int = 40) -> list[str]:
    if not (text or "").strip():
        return []
    _ensure_importable()
    from domain_terms import llm_client  # noqa: WPS433

    snippet = text.strip()[:6000]  # bound the prompt
    messages = [
        {"role": "system", "content": _EXTRACT_SYSTEM},
        {"role": "user", "content": f"最多抽取 {max_terms} 个候选词。文本：\n{snippet}"},
    ]
    try:
        data = llm_client.chat_json(messages, max_tokens=3000, temperature=0.3)
    except Exception:
        return []
    out, seen = [], set()
    for item in data if isinstance(data, list) else []:
        term = (item if isinstance(item, str) else "").strip()
        if term and 2 <= len(term) <= 8 and term not in seen:
            seen.add(term)
            out.append(term)
        if len(out) >= max_terms:
            break
    return out


def review_candidates(terms: list[str], concurrency: int = 6) -> dict[str, Any]:
    """Dedup-check + 3-gate judge each candidate CONCURRENTLY, no writes.

    Returns a verdict per term so the frontend can let the user override.
    """
    from concurrent.futures import ThreadPoolExecutor

    try:
        _ensure_importable()
        from domain_terms import pipeline  # noqa: WPS433
    except Exception as exc:
        return {"ok": False, "error": f"无法加载判别流水线: {exc}"}

    try:
        dic = _load_dictionary()
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    uniq: list[str] = []
    results: list[dict[str, Any]] = []
    seen = set()
    for term in terms:
        term = (term or "").strip()
        if not term or term in seen:
            continue
        seen.add(term)
        is_dup, why = dic.is_duplicate(term)
        if is_dup:
            results.append({"term": term, "status": "duplicate", "reason": why})
        else:
            uniq.append(term)

    def _judge(term: str) -> dict[str, Any]:
        try:
            v = pipeline.score_candidate(term)
        except Exception as exc:
            return {"term": term, "status": "error", "reason": str(exc)}
        return {
            "term": term,
            "status": "accept" if v.get("accepted") else "reject",
            "domain": v.get("domain"),
            "subdomain": v.get("subdomain"),
            "domain_fit": v.get("domain_fit"),
            "confusability": v.get("confusability"),
            "final_score": v.get("final_score"),
            "confusable_terms": v.get("confusable_terms") or [],
            "reason": v.get("reason", ""),
        }

    if uniq:
        with ThreadPoolExecutor(max_workers=max(1, min(concurrency, len(uniq)))) as pool:
            results.extend(pool.map(_judge, uniq))

    order = {"accept": 0, "reject": 1, "duplicate": 2, "error": 3}
    results.sort(key=lambda r: (order.get(r["status"], 9), -(r.get("final_score") or 0)))
    n_accept = sum(1 for r in results if r["status"] == "accept")
    n_reject = sum(1 for r in results if r["status"] == "reject")
    n_dup = sum(1 for r in results if r["status"] == "duplicate")
    return {"ok": True, "n_total": len(results), "n_accept": n_accept,
            "n_reject": n_reject, "n_dup": n_dup, "candidates": results}


def commit_terms(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Add user-approved terms to the dictionary. Honors user overrides:
    accepted-by-judge terms and force-added (judge-rejected/manual) terms alike.
    """
    try:
        _ensure_importable()
        from domain_terms import config, dictionary  # noqa: WPS433
    except Exception as exc:
        return {"ok": False, "error": f"无法加载 domain_terms: {exc}"}

    dic = dictionary.Dictionary()
    added, skipped = [], []
    for item in items or []:
        term = (item.get("term") or "").strip()
        domain = (item.get("domain") or "").strip()
        if not term:
            continue
        if domain not in config.DOMAINS:
            skipped.append({"term": term, "reason": f"domain 非法: {domain or '(空)'}"})
            continue
        is_dup, why = dic.is_duplicate(term)
        if is_dup:
            skipped.append({"term": term, "reason": f"duplicate:{why}"})
            continue
        confus = float(item.get("confusability") or 0.7)
        final = float(item.get("final_score") or 0.7)
        entry = dictionary.make_entry(
            term=term, domain=domain, subdomain=item.get("subdomain") or "",
            confusable_terms=item.get("confusable_terms") or [],
            confusability=confus, final_score=final,
            source=item.get("source") or "doc_review",
            rationale=item.get("rationale") or "user_approved",
        )
        entry["review_status"] = "user_approved"
        dic.add(entry)
        added.append({"term": term, "domain": domain})
    if added:
        dic.save()
    return {"ok": True, "n_added": len(added), "n_skipped": len(skipped),
            "dict_size": len(dic.terms), "added": added, "skipped": skipped}


# ---------------------------------------------------------------------------
# Tool 1: update_dictionary
# ---------------------------------------------------------------------------
def update_dictionary(args: dict[str, Any]) -> dict[str, Any]:
    mode = (args.get("mode") or "stats").strip().lower()

    if mode == "stats":
        return dictionary_stats()

    try:
        _ensure_importable()
        from domain_terms import config, dictionary, pipeline  # noqa: WPS433
    except Exception as exc:
        return {"ok": False, "error": f"无法加载 domain_terms: {exc}"}

    dry_run = bool(args.get("dry_run", False))

    if mode == "ingest":
        terms = [t for t in (args.get("terms") or []) if isinstance(t, str) and t.strip()]
        if not terms:
            return {"ok": False, "error": "ingest 模式需要非空的 terms 列表"}
        return _ingest(terms, dry_run=dry_run)

    if mode == "generate":
        per_domain = int(args.get("per_domain", 8))
        domains = args.get("domains") or list(config.DOMAINS)
        domains = [d for d in domains if d in config.DOMAINS]
        if not domains:
            return {"ok": False, "error": f"domains 必须取自 10 个领域之一: {list(config.DOMAINS)}"}
        try:
            from domain_terms.sources import claude_generate as gen  # noqa: WPS433
        except Exception as exc:
            return {"ok": False, "error": f"无法加载生成源 claude_generate: {exc}"}

        dic = dictionary.Dictionary()
        existing_by_domain: dict[str, list[str]] = {}
        for t in dic.terms:
            existing_by_domain.setdefault(t["domain"], []).append(t["term"])

        candidates: list[str] = []
        per_domain_counts: dict[str, int] = {}
        errors: list[str] = []
        for dom in domains:
            try:
                got = gen.generate(dom, existing_by_domain.get(dom, []), n=per_domain)
            except Exception as exc:
                errors.append(f"{dom}: {exc}")
                continue
            per_domain_counts[dom] = len(got)
            candidates += got

        # dedup within this batch, preserve order
        seen, uniq = set(), []
        for c in candidates:
            if c not in seen:
                seen.add(c)
                uniq.append(c)

        result = _ingest(uniq, dry_run=dry_run, dic=dic)
        result["generated_per_domain"] = per_domain_counts
        if errors:
            result["generation_errors"] = errors
        return result

    return {"ok": False, "error": f"未知 mode: {mode}（可选 stats / ingest / generate）"}


def _ingest(terms: list[str], *, dry_run: bool, dic=None) -> dict[str, Any]:
    from domain_terms import dictionary, pipeline  # noqa: WPS433

    dic = dic if dic is not None else dictionary.Dictionary()
    try:
        summary = pipeline.ingest(terms, dic=dic, dry_run=dry_run)
    except Exception as exc:
        return {"ok": False, "error": f"判别/入库失败: {exc}"}

    counts: dict[str, int] = {}
    for t in dic.terms:
        counts[t.get("domain", "")] = counts.get(t.get("domain", ""), 0) + 1

    return {
        "ok": True,
        "dry_run": dry_run,
        "n_candidates": len(terms),
        "n_added": summary["n_added"],
        "n_rejected": summary["n_rejected"],
        "n_dup": summary["n_dup"],
        "dict_size": summary["dict_size"],
        "domain_counts": counts,
        "added": [
            {
                "term": e["term"],
                "domain": e["domain"],
                "final_score": e["auto_meta"]["final_score"],
                "confusable_terms": e.get("confusable_terms", []),
            }
            for e in summary["added"]
        ],
        "rejected": [{"term": t, "reason": r} for t, r in summary["rejected"]],
    }


# ---------------------------------------------------------------------------
# Tool 2: recognize_and_correct
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def _retriever(dict_path: str):
    _ensure_importable()
    from context_retrieval import EntityRetriever  # noqa: WPS433

    return EntityRetriever(dict_path)


def recognize_and_correct(args: dict[str, Any]) -> dict[str, Any]:
    text = (args.get("text") or "").strip()
    if not text:
        return {"ok": False, "error": "需要待纠错的转写文本 text"}

    requested_domain = args.get("domain") or None
    auto_domain = bool(args.get("auto_domain", True))
    top_k = int(args.get("top_k", 30))
    do_correct = (args.get("mode") or "correct").strip().lower() != "retrieve_only"

    try:
        _ensure_importable()
        from domain_terms import config  # noqa: WPS433

        retriever = _retriever(str(config.DICT_PATH))
    except Exception as exc:
        return {"ok": False, "error": f"无法加载检索器: {exc}"}

    # ---- domain selection -------------------------------------------------
    # If the caller fixed a domain, honor it. Otherwise infer the dominant
    # domain from an unfiltered pass and re-retrieve filtered (tighter, less
    # over-biasing), falling back to unfiltered when the filter starves recall.
    inferred_domain = None
    used_domain = requested_domain
    try:
        if requested_domain:
            retrieved = retriever.retrieve(text, domain_label=requested_domain, k=top_k)
        elif auto_domain:
            inferred_domain, raw = _infer_domain(retriever, text, top_k)
            if inferred_domain:
                filtered = retriever.retrieve(text, domain_label=inferred_domain, k=top_k)
                if len(filtered) >= max(3, top_k // 4):
                    retrieved, used_domain = filtered, inferred_domain
                else:
                    retrieved, inferred_domain = raw[:top_k], None  # recall too low -> fall back
            else:
                retrieved = raw[:top_k]
        else:
            retrieved = retriever.retrieve(text, domain_label=None, k=top_k)
    except Exception as exc:
        return {"ok": False, "error": f"检索失败: {exc}"}

    out: dict[str, Any] = {
        "ok": True,
        "input_text": text,
        "requested_domain": requested_domain,
        "inferred_domain": inferred_domain,
        "domain": used_domain,
        "top_k": top_k,
        "retrieved": retrieved,
    }

    if not do_correct or not retrieved:
        out["corrected_text"] = text
        out["applied_terms"] = []
        if not retrieved:
            out["note"] = "检索为空，未做替换"
        return out

    try:
        corrected = _llm_correct(text, retrieved, used_domain)
    except Exception as exc:
        out["corrected_text"] = text
        out["correction_error"] = str(exc)
        out["applied_terms"] = []
        return out

    applied = [t for t in retrieved if t in corrected and t not in text]
    out["corrected_text"] = corrected
    out["applied_terms"] = applied
    return out


def _infer_domain(retriever, text: str, k: int) -> tuple[str | None, list[str]]:
    """Infer the dominant domain from an unfiltered retrieval.

    Returns (domain_or_None, raw_ranked_terms). EntityRetriever.index entries are
    (syllables, canonical, weight, domain), so we map each retrieved term back to
    its domain and take the plurality when it is clear enough.
    """
    from collections import Counter

    raw = retriever.retrieve(text, domain_label=None, k=max(k, 40))
    if not raw:
        return None, raw
    term_to_domain: dict[str, str] = {}
    for _syl, canon, _w, dom in retriever.index:
        if dom:
            term_to_domain.setdefault(canon, dom)
    counts = Counter(term_to_domain[t] for t in raw if t in term_to_domain)
    if not counts:
        return None, raw
    domain, n = counts.most_common(1)[0]
    # require a real plurality so we don't over-filter on a coincidental hit
    if n >= 2 and n >= 0.34 * len(raw):
        return domain, raw
    return None, raw


_CORRECT_SYSTEM = (
    "你是一个语音识别后处理纠错器。输入是一段 ASR 初步转写，可能含同音/近音错字。"
    "只做必要的术语级纠错，绝不改写语义、语气或正常用词。只输出修正后的文本，不要任何解释。"
)


def _build_correct_prompt(text: str, terms: list[str], domain: str | None = None) -> str:
    term_str = "、".join(terms)
    domain_line = f"该段大致属于「{domain}」领域。\n" if domain else ""
    return (
        "下面是一段语音识别的初步转写结果，其中可能有同音/近音导致的错字。\n"
        f"{domain_line}"
        f"这是一份**仅供参考**的候选专业术语表（可能含与本段无关的干扰词）：{term_str}。\n"
        "纠错规则：\n"
        "1. 仅当初步转写中某处发音与表中某术语**高度吻合**、且明显是该术语被识别错时，才替换为该术语的正确写法。\n"
        "2. 发音不吻合的，一律保持初步转写原样，**绝对不要**因为某个词在表里就硬塞进去。\n"
        "3. 表里没有涉及的内容原样保留。\n"
        "只输出修正后的完整文本，不要添加任何说明。\n\n"
        f"初步转写：{text}"
    )


def _llm_correct(text: str, terms: list[str], domain: str | None = None) -> str:
    from domain_terms import llm_client  # noqa: WPS433

    messages = [
        {"role": "system", "content": _CORRECT_SYSTEM},
        {"role": "user", "content": _build_correct_prompt(text, terms, domain)},
    ]
    reply = llm_client.chat(messages, max_tokens=1500, temperature=0.0)
    # The model is told to output only the text; strip stray fences/quotes.
    cleaned = reply.strip().strip("`").strip()
    return cleaned or text
