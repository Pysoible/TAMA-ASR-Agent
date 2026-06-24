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
