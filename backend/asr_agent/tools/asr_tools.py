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
import re
import sys
import difflib
import random
from functools import lru_cache
from pathlib import Path
from typing import Any

from asr_agent.tools import tama

# GB/T 4754-2017 国民经济行业分类 —— 20 个门类（标准顶层类目）。
# 新领域必须从「现有领域 + 这 20 个标准门类」里取，保证与词库既有分类口径一致。
GB_T_4754_SECTIONS = [
    "农、林、牧、渔业", "采矿业", "制造业", "电力、热力、燃气及水生产和供应业", "建筑业",
    "批发和零售业", "交通运输、仓储和邮政业", "住宿和餐饮业", "信息传输、软件和信息技术服务业",
    "金融业", "房地产业", "租赁和商务服务业", "科学研究和技术服务业", "水利、环境和公共设施管理业",
    "居民服务、修理和其他服务业", "教育", "卫生和社会工作", "文化、体育和娱乐业",
    "公共管理、社会保障和社会组织", "国际组织",
]


def _norm_domain(s: str) -> str:
    return re.sub(r"[\s、，,（）()和及]", "", s or "")


def allowed_domains() -> list[str]:
    """既有 10 领域 + GB/T 4754 的 20 门类（去重，保序）。"""
    _ensure_importable()
    from domain_terms import config  # noqa: WPS433

    out, seen = [], set()
    for d in list(config.DOMAINS) + GB_T_4754_SECTIONS:
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


# 常见口语领域名 -> GB/T 4754 门类（应对判别器偶尔不照搬清单）
_DOMAIN_ALIASES = {
    "医疗": "卫生和社会工作", "医疗健康": "卫生和社会工作", "医学": "卫生和社会工作",
    "卫生": "卫生和社会工作", "健康": "卫生和社会工作", "生物医药": "卫生和社会工作",
    "信息技术": "信息传输、软件和信息技术服务业", "it": "信息传输、软件和信息技术服务业",
    "互联网": "信息传输、软件和信息技术服务业", "软件": "信息传输、软件和信息技术服务业",
    "通信": "信息传输、软件和信息技术服务业", "计算机": "信息传输、软件和信息技术服务业",
    "法律": "租赁和商务服务业", "法务": "租赁和商务服务业",
    "农业": "农、林、牧、渔业", "交通": "交通运输、仓储和邮政业", "物流": "交通运输、仓储和邮政业",
    "餐饮": "住宿和餐饮业", "酒店": "住宿和餐饮业", "环保": "水利、环境和公共设施管理业",
    "环境": "水利、环境和公共设施管理业", "科研": "科学研究和技术服务业",
    "文化": "文化、体育和娱乐业", "体育": "文化、体育和娱乐业", "娱乐": "文化、体育和娱乐业",
    "传媒": "文化、体育和娱乐业",
}

_DOMAIN_TEXT_CUES = {
    "信息传输、软件和信息技术服务业": [
        "模型", "大模型", "智能体", "算法", "ai", "agent", "千问", "通义", "推理", "训练", "算力", "代码",
    ],
    "商贸与零售行业": [
        "企微", "导购", "团购", "云店", "小程序", "私域", "门店", "零售", "货盘", "分销",
    ],
}


def canonical_domain(name: str) -> str | None:
    """把判别器给的领域名规范化到允许集合里的标准名；映射不上返回 None。"""
    if not name:
        return None
    allowed = allowed_domains()
    nmap = {_norm_domain(a): a for a in allowed}
    n = _norm_domain(name)
    if n in nmap:
        return nmap[n]
    if n in {_norm_domain(k): None for k in _DOMAIN_ALIASES} or name.strip().lower() in _DOMAIN_ALIASES:
        alias = _DOMAIN_ALIASES.get(name.strip().lower()) or next(
            (v for k, v in _DOMAIN_ALIASES.items() if _norm_domain(k) == n), None)
        if alias:
            return alias
    for a in allowed:  # 宽松包含匹配（应对门类名长短差异）
        na = _norm_domain(a)
        if n and (n in na or na in n):
            return a
    return None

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
    "你是专业术语抽取器。从给定文本里挑出**中文专业术语/领域词**，目标是『语音识别(ASR)可能识别错』"
    "的专业词——**不限行业领域**（制造、医疗、信息技术、法律、教育、金融、能源、建筑……都可以）。"
    "规则：①每个词 2-8 个汉字；②去掉太常见的通用词(如 公司/管理/工作)和纯数字/英文/人名/公司名/地名；"
    "③偏向生僻、近音易混、行业黑话的词；④只输出 JSON 数组，形如 "
    '["坍落度","房室传导阻滞"]，不要任何解释。'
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


def _open_judge_system() -> str:
    from domain_terms import config  # noqa: WPS433

    existing = "、".join(config.DOMAINS)
    sections = "、".join(GB_T_4754_SECTIONS)
    return (
        "你判断一个中文词，用于语音识别(ASR)领域纠错词库。请判断：\n"
        "1) 它属于哪个领域。**domain 字段必须从下面两个清单里原样选一个，不得自创名称**：\n"
        f"   【现有领域】（优先选）：{existing}\n"
        f"   【GB/T 4754 标准门类】（现有领域都不合适时，从这里选最贴切的一个）：{sections}\n"
        "2) domain_fit：0-1，该词确实属于所选领域的把握。\n"
        "3) confusability：0-1，ASR 是否容易把它识别错——生僻字/近音混淆/有同音更常用词→高分；"
        "像『医院』『公司』这种常见、不易错的词→接近 0。\n"
        "4) confusable_terms：2-4 个该词最可能被 ASR 写错的同音/近音词。\n"
        '只输出 JSON：{"domain":"...","domain_fit":0.x,"confusability":0.x,'
        '"confusable_terms":["...","..."],"reason":"一句话"}。不要任何解释。'
    )


def _judge_open(term: str) -> dict[str, Any]:
    """Open-domain judge: domain constrained to (existing 10 + GB/T 4754 门类).

    Never rejects on domain membership; only the ASR-confusability bar applies.
    The returned domain is canonicalized to a standard category name.
    """
    from domain_terms import config, llm_client  # noqa: WPS433

    try:
        data = llm_client.chat_json(
            [{"role": "system", "content": _open_judge_system()}, {"role": "user", "content": term}],
            max_tokens=2000, temperature=0.2,
        )
    except Exception as exc:
        return {"term": term, "status": "error", "reason": str(exc)}
    if not isinstance(data, dict):
        return {"term": term, "status": "error", "reason": "判别返回非预期格式"}

    raw_domain = (data.get("domain") or "").strip()
    domain = canonical_domain(raw_domain)
    try:
        fit = float(data.get("domain_fit") or 0)
        confus = float(data.get("confusability") or 0)
    except (TypeError, ValueError):
        fit, confus = 0.0, 0.0
    cf = [c for c in (data.get("confusable_terms") or []) if isinstance(c, str)]

    if not domain:
        return {"term": term, "status": "reject", "domain": raw_domain or None,
                "domain_fit": round(fit, 3), "confusability": round(confus, 3),
                "final_score": 0.0, "confusable_terms": cf,
                "reason": f"领域不在标准类目（{raw_domain or '未给出'}）", "is_new_domain": False}

    accepted = confus >= config.CONFUSABILITY_MIN
    reason = (data.get("reason", "") or "ASR 易错的专业词") if accepted else f"confusability<{config.CONFUSABILITY_MIN} (ASR 不易错)"
    return {
        "term": term,
        "status": "accept" if accepted else "reject",
        "domain": domain,
        "domain_fit": round(fit, 3),
        "confusability": round(confus, 3),
        "final_score": round(fit * confus, 3),
        "confusable_terms": cf,
        "reason": reason,
        "is_new_domain": domain not in config.DOMAINS,
    }


def review_candidates(terms: list[str], concurrency: int = 6, open_domain: bool = False) -> dict[str, Any]:
    """Dedup-check + judge each candidate CONCURRENTLY, no writes.

    open_domain=False → the strict 10-domain pipeline judge.
    open_domain=True  → name any domain (new ones flagged is_new_domain), only the
    ASR-confusability bar applies. Returns a verdict per term for user override.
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
            results.append({"term": term, "status": "duplicate", "reason": why, "is_new_domain": False})
        else:
            uniq.append(term)

    def _judge_strict(term: str) -> dict[str, Any]:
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
            "is_new_domain": False,
        }

    judge = _judge_open if open_domain else _judge_strict
    if uniq:
        with ThreadPoolExecutor(max_workers=max(1, min(concurrency, len(uniq)))) as pool:
            results.extend(pool.map(judge, uniq))

    order = {"accept": 0, "reject": 1, "duplicate": 2, "error": 3}
    results.sort(key=lambda r: (order.get(r["status"], 9), -(r.get("final_score") or 0)))
    n_accept = sum(1 for r in results if r["status"] == "accept")
    n_reject = sum(1 for r in results if r["status"] == "reject")
    n_dup = sum(1 for r in results if r["status"] == "duplicate")
    n_new = sum(1 for r in results if r["status"] == "accept" and r.get("is_new_domain"))
    return {"ok": True, "n_total": len(results), "n_accept": n_accept,
            "n_reject": n_reject, "n_dup": n_dup, "n_new_domain": n_new, "candidates": results}


def judge_terms_preview(terms_list: list[dict[str, Any]]) -> dict[str, Any]:
    """Preview domain judgment for terms without committing."""
    from concurrent.futures import ThreadPoolExecutor

    try:
        _ensure_importable()
        from domain_terms import dictionary
        dic = dictionary.Dictionary()
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    uniq_terms: list[dict[str, Any]] = []
    seen = set()
    for item in terms_list or []:
        term = (item.get("term") or "").strip()
        if not term or term in seen:
            continue
        seen.add(term)
        uniq_terms.append({"term": term, "original": (item.get("original") or "").strip()})

    if not uniq_terms:
        return {"ok": False, "error": "没有有效的术语"}

    with ThreadPoolExecutor(max_workers=min(6, len(uniq_terms))) as pool:
        judged = list(pool.map(lambda u: {**u, **({"judge": _judge_open(u["term"])} if _judge_open else {})}, uniq_terms))
        # Actually _judge_open always available; fix lambda
        judged = list(pool.map(lambda u: {**u, "judge": _judge_open(u["term"])}, uniq_terms))

    results: list[dict[str, Any]] = []
    for item in judged:
        j = item["judge"]
        is_dup, dup_why = dic.is_duplicate(item["term"])
        status = j.get("status", "error")
        if is_dup:
            status = "duplicate"
            j["reason"] = f"词库已有: {dup_why}"
        results.append({
            "term": item["term"],
            "original": item["original"],
            "domain": j.get("domain") if status == "accept" else None,
            "status": status,
            "domain_fit": j.get("domain_fit"),
            "confusability": j.get("confusability"),
            "final_score": j.get("final_score"),
            "confusable_terms": j.get("confusable_terms", []),
            "reason": j.get("reason", ""),
        })

    n_accept = sum(1 for r in results if r["status"] == "accept")
    return {"ok": True, "n_total": len(results), "n_accept": n_accept, "results": results}


def judge_and_commit_terms(terms_list: list[dict[str, Any]]) -> dict[str, Any]:
    """Judge and commit terms from text correction: domain classification + confusability.

    Each item should have ``term`` and ``original`` (the mistaken form).
    Runs the open-domain judge pipeline first, then commits only terms that pass
    the ASR-confusability bar.
    """
    from concurrent.futures import ThreadPoolExecutor

    try:
        _ensure_importable()
        from domain_terms import config, dictionary
    except Exception as exc:
        return {"ok": False, "error": f"无法加载 domain_terms: {exc}"}

    # Extract unique terms
    uniq_terms: list[dict[str, Any]] = []
    seen = set()
    for item in terms_list or []:
        term = (item.get("term") or "").strip()
        if not term or term in seen:
            continue
        seen.add(term)
        uniq_terms.append({"term": term, "original": (item.get("original") or "").strip()})

    if not uniq_terms:
        return {"ok": False, "error": "没有有效的术语"}

    # Step 1: Judge each term with open-domain LLM pipeline
    judged: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(6, len(uniq_terms))) as pool:
        judged = list(pool.map(lambda u: {**u, **_judge_open(u["term"])}, uniq_terms))

    # Step 2: Commit only terms that pass
    dic = dictionary.Dictionary()
    added, skipped = [], []

    for item in judged:
        term = item["term"]
        status = item.get("status", "")
        domain = item.get("domain", "")
        reason = item.get("reason", "")
        is_dup, dup_why = dic.is_duplicate(term)

        if is_dup:
            skipped.append({"term": term, "reason": f"词库已有: {dup_why}", "status": "duplicate"})
            continue

        if status != "accept":
            skipped.append({"term": term, "reason": reason or "判别未通过", "status": status})
            continue

        if not domain:
            skipped.append({"term": term, "reason": "领域判别失败", "status": "reject"})
            continue

        entry = dictionary.make_entry(
            term=term,
            domain=domain,
            subdomain=item.get("subdomain") or "",
            confusable_terms=list(set(filter(None, (item.get("confusable_terms") or []) + [item.get("original")]))),
            confusability=float(item.get("confusability") or 0.7),
            final_score=float(item.get("final_score") or 0.7),
            source="text_correct",
            rationale=f"文本纠错导入: {item.get('original', '')} → {term}",
        )
        entry["review_status"] = "user_approved"
        dic.add(entry)
        added.append({
            "term": term,
            "domain": domain,
            "final_score": entry["auto_meta"]["final_score"],
            "confusable_terms": entry.get("confusable_terms", []),
        })

    if added:
        dic.save()

    return {
        "ok": True,
        "n_total": len(judged),
        "n_added": len(added),
        "n_skipped": len(skipped),
        "dict_size": len(dic.terms),
        "added": added,
        "skipped": skipped,
    }


def commit_terms(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Add user-approved terms to the dictionary. Honors user overrides:
    accepted-by-judge terms and force-added (judge-rejected/manual) terms alike.
    """
    try:
        _ensure_importable()
        from domain_terms import dictionary  # noqa: WPS433
    except Exception as exc:
        return {"ok": False, "error": f"无法加载 domain_terms: {exc}"}

    dic = dictionary.Dictionary()
    added, skipped = [], []
    for item in items or []:
        term = (item.get("term") or "").strip()
        domain = (item.get("domain") or "").strip()
        if not term:
            continue
        # Domain is no longer restricted to the original 10 — a non-empty domain
        # the user approved may create a new class in the dictionary.
        if not domain or len(domain) > 20:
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
        shortlisted_counts: dict[str, int] = {}
        errors: list[str] = []
        for dom in domains:
            try:
                raw_target = max(per_domain * 3, 12)
                got = gen.generate(dom, existing_by_domain.get(dom, []), n=raw_target)
            except Exception as exc:
                errors.append(f"{dom}: {exc}")
                continue
            per_domain_counts[dom] = len(got)
            ranked = _rank_generated_candidates(dom, got, limit=max(per_domain * 2, per_domain))
            shortlisted_counts[dom] = len(ranked)
            candidates += ranked

        # dedup within this batch, preserve order
        seen, uniq = set(), []
        for c in candidates:
            if c not in seen:
                seen.add(c)
                uniq.append(c)

        result = _ingest(uniq, dry_run=dry_run, dic=dic)
        result["generated_per_domain"] = per_domain_counts
        result["shortlisted_per_domain"] = shortlisted_counts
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


def _candidate_generation_features(term: str) -> dict[str, float]:
    _ensure_importable()
    from domain_terms import scoring  # noqa: WPS433

    return scoring.explain(term)


def _is_overly_obscure_candidate(term: str, features: dict[str, float]) -> bool:
    rarity = float(features.get("char_rarity") or 0.0)
    confusion = float(features.get("confusion_pinyin") or 0.0)
    heuristic = float(features.get("heuristic_confusability") or 0.0)
    return len(term) >= 3 and rarity >= 0.34 and confusion < 0.2 and heuristic >= 0.65


def _has_strong_confusion_signal(term: str, features: dict[str, float]) -> bool:
    heuristic = float(features.get("heuristic_confusability") or 0.0)
    confusion = float(features.get("confusion_pinyin") or 0.0)
    rarity = float(features.get("char_rarity") or 0.0)
    length_shape = float(features.get("length_shape") or 0.0)
    if confusion >= 0.26:
        return True
    if heuristic >= 0.78 and rarity <= 0.18:
        return True
    if len(term) <= 3 and heuristic >= 0.74 and confusion >= 0.18 and length_shape >= 0.8:
        return True
    return False


def _generated_candidate_priority(term: str, features: dict[str, float]) -> float:
    heuristic = float(features.get("heuristic_confusability") or 0.0)
    confusion = float(features.get("confusion_pinyin") or 0.0)
    rarity = float(features.get("char_rarity") or 0.0)
    length_shape = float(features.get("length_shape") or 0.0)
    rarity_penalty = max(0.0, rarity - 0.22) * 0.9
    return round(0.55 * heuristic + 0.35 * confusion + 0.10 * length_shape - rarity_penalty, 4)


def _rank_generated_candidates(domain: str, candidates: list[str], limit: int) -> list[str]:
    del domain  # reserved for future domain-specific weighting
    seen: set[str] = set()
    scored: list[tuple[float, str]] = []
    for term in candidates:
        cleaned = term.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        features = _candidate_generation_features(cleaned)
        if _is_overly_obscure_candidate(cleaned, features):
            continue
        if not _has_strong_confusion_signal(cleaned, features):
            continue
        scored.append((_generated_candidate_priority(cleaned, features), cleaned))
    scored.sort(key=lambda item: (-item[0], item[1]))
    if limit <= 0:
        return [term for _, term in scored]
    return [term for _, term in scored[:limit]]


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
    soft_domain_hint = requested_domain or _infer_text_domain_hint(text)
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
        "domain": used_domain or soft_domain_hint,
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
        corrected, correction_source = _resolve_correction(text, retrieved, used_domain or soft_domain_hint)
    except Exception as exc:
        out["corrected_text"] = text
        out["correction_error"] = str(exc)
        out["applied_terms"] = []
        return out

    applied = [t for t in retrieved if t in corrected and t not in text]
    out["corrected_text"] = corrected
    out["applied_terms"] = applied
    out["correction_source"] = correction_source
    return out


# ---------------------------------------------------------------------------
# Tool 3: tama_process_turn
# ---------------------------------------------------------------------------
def _retrieve_domain_candidates(
    *,
    text: str,
    requested_domain: str | None,
    auto_domain: bool,
    top_k: int,
) -> tuple[list[str], str | None, str | None, str | None]:
    _ensure_importable()
    from domain_terms import config  # noqa: WPS433

    retriever = _retriever(str(config.DICT_PATH))
    inferred_domain = None
    soft_domain_hint = requested_domain or _infer_text_domain_hint(text)
    used_domain = requested_domain
    if requested_domain:
        retrieved = retriever.retrieve(text, domain_label=requested_domain, k=top_k)
    elif auto_domain:
        inferred_domain, raw = _infer_domain(retriever, text, top_k)
        if inferred_domain:
            filtered = retriever.retrieve(text, domain_label=inferred_domain, k=top_k)
            if len(filtered) >= max(3, top_k // 4):
                retrieved, used_domain = filtered, inferred_domain
            else:
                retrieved, inferred_domain = raw[:top_k], None
        else:
            retrieved = raw[:top_k]
    else:
        retrieved = retriever.retrieve(text, domain_label=None, k=top_k)
    return retrieved, requested_domain, inferred_domain, used_domain or soft_domain_hint


_NBEST_DOMAIN_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "for", "from", "in", "is", "it", "of", "on",
    "or", "that", "the", "this", "to", "use", "used", "we", "will", "with",
}


def _derive_domain_candidates_from_asr_context(
    *,
    text: str,
    nbest: list[str],
    top_k: int,
) -> list[str]:
    """Use ASR alternatives as weak domain hints when the lexicon has no hit."""
    if not nbest:
        return []

    current_tokens = {token.lower() for token in re.findall(r"[A-Za-z][A-Za-z0-9+.-]*", text)}
    candidates: list[str] = []
    seen: set[str] = set()
    for alt in nbest:
        for token in re.findall(r"[A-Za-z][A-Za-z0-9+]*(?:[-.][A-Za-z0-9+]+)*", alt):
            norm = token.lower()
            if norm in seen or norm in current_tokens or norm in _NBEST_DOMAIN_STOPWORDS:
                continue
            has_domain_shape = (
                "-" in token
                or "+" in token
                or any(char.isdigit() for char in token)
                or (any(char.isupper() for char in token[1:]) and any(char.islower() for char in token))
                or token.isupper()
            )
            if not has_domain_shape:
                continue
            seen.add(norm)
            candidates.append(token)
            if len(candidates) >= max(1, top_k):
                return candidates
    return candidates


def tama_process_turn(args: dict[str, Any]) -> dict[str, Any]:
    """Run the paper-facing TAMA decision process for one long-form ASR turn.

    TAMA does not use the legacy domain dictionary by default. Domain evidence
    comes from explicit TAMA candidates, ASR alternatives, temporal memory, or an
    explicit legacy opt-in for compatibility demos.
    """
    text = (args.get("text") or "").strip()
    if not text:
        return {"ok": False, "error": "需要当前 ASR 转写文本 text"}

    session_id = str(args.get("session_id") or "default")
    speaker = args.get("speaker") or None
    requested_domain = args.get("domain") or None
    auto_domain = bool(args.get("auto_domain", True))
    top_k = int(args.get("top_k", 30))
    mode = (args.get("mode") or "correct").strip().lower()
    do_correct = mode != "retrieve_only"
    persist_memory = bool(args.get("persist_memory", True))
    interactive = bool(args.get("interactive", False))
    user_confirmed = bool(args.get("user_confirmed", False))
    use_legacy_dictionary = bool(args.get("use_legacy_dictionary", False))

    nbest = list(args.get("nbest") or [])
    retrieved = list(args.get("domain_candidates") or [])
    domain_candidate_source = "provided" if retrieved else "none"
    inferred_domain = None
    used_domain = requested_domain or _infer_text_domain_hint(text)
    retrieval_error = None
    if not retrieved and use_legacy_dictionary:
        try:
            retrieved, requested_domain, inferred_domain, used_domain = _retrieve_domain_candidates(
                text=text,
                requested_domain=requested_domain,
                auto_domain=auto_domain,
                top_k=top_k,
            )
            if retrieved:
                domain_candidate_source = "legacy_dictionary"
        except Exception as exc:
            retrieval_error = str(exc)
    if not retrieved:
        retrieved = _derive_domain_candidates_from_asr_context(
            text=text,
            nbest=nbest,
            top_k=top_k,
        )
        if retrieved:
            domain_candidate_source = "asr_context_fallback"

    common = {
        "text": text,
        "memory_items": args.get("memory_items") or [],
        "domain_candidates": retrieved,
        "nbest": nbest,
        "confidence": args.get("confidence") or {},
        "speaker": speaker,
        "domain": used_domain,
        "session_id": session_id,
        "interactive": interactive,
        "user_confirmed": user_confirmed,
        "top_k": min(max(1, top_k), 12),
    }
    preview = tama.run_decision_process(**common, persist_memory=False)
    action_names = {item.get("action") for item in preview.get("actions", [])}

    corrected = str(args.get("corrected_text") or text)
    correction_source = "provided" if args.get("corrected_text") else "unchanged"
    correction_error = None
    if do_correct and "CORRECT" in action_names and retrieved and not args.get("corrected_text"):
        try:
            corrected, correction_source = _resolve_correction(text, retrieved[:top_k], used_domain)
        except Exception as exc:
            correction_error = str(exc)
            corrected = text
            correction_source = "error"

    decision_result = tama.run_decision_process(
        **common,
        persist_memory=persist_memory,
        corrected_text=corrected,
    )
    applied = [term for term in retrieved if term in corrected and term not in text]
    out: dict[str, Any] = {
        "ok": True,
        "input_text": text,
        "corrected_text": corrected,
        "final_text": corrected,
        "requested_domain": requested_domain,
        "inferred_domain": inferred_domain,
        "domain": used_domain,
        "top_k": top_k,
        "retrieved": retrieved,
        "domain_candidate_source": domain_candidate_source,
        "applied_terms": applied,
        "correction_source": correction_source,
        "retrieval_error": retrieval_error,
    }
    if correction_error:
        out["correction_error"] = correction_error
    out.update(decision_result)
    return out
def correct_text_with_diff(text: str, domain: str | None = None, top_k: int = 30) -> dict[str, Any]:
    """Run correction and return a structured diff so the frontend can render changes.

    Returns the correction result plus a list of diff segments categorised as
    ``equal``, ``delete``, ``replace``, or ``insert``, each with the affected
    span and (for replacements) the corresponding term that maps to the
    dictionary when possible.
    """
    import difflib

    result = recognize_and_correct({
        "text": text, "domain": domain, "top_k": top_k, "mode": "correct",
    })
    if not result.get("ok"):
        return result

    original = text
    corrected = result.get("corrected_text") or original

    # Fine-grained character diff
    sm = difflib.SequenceMatcher(None, original, corrected)
    segments: list[dict[str, Any]] = []

    raw_retrieved: list[str] = result.get("retrieved") or []
    retrieved_set = set(raw_retrieved)

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            if i1 < i2:
                segments.append({"kind": "equal", "original": original[i1:i2], "corrected": corrected[j1:j2]})
        elif tag == "delete":
            seg_text = original[i1:i2]
            matched = _best_match_term(seg_text, retrieved_set)
            segments.append({"kind": "delete", "original": seg_text, "corrected": "", "term": matched})
        elif tag == "insert":
            seg_text = corrected[j1:j2]
            matched = _best_match_term(seg_text, retrieved_set)
            segments.append({"kind": "insert", "original": "", "corrected": seg_text, "term": matched})
        elif tag == "replace":
            old = original[i1:i2]
            new = corrected[j1:j2]
            old_matched = _best_match_term(old, retrieved_set)
            new_matched = _best_match_term(new, retrieved_set)
            segments.append({"kind": "replace", "original": old, "corrected": new,
                             "term": new_matched or old_matched or new})

    # Merge adjacent single-char replaces with surrounding equal Chinese chars
    # so that "包→报" + "验" becomes "包验→报验" (word-level correction)
    segments = _merge_adjacent_chinese(segments)

    result["diff"] = segments
    result["original_text"] = original

    # Compute applied_terms from ALL diff corrections, not just dict-matched
    corrected_terms: list[str] = []
    dict_matched_terms: list[str] = []
    for s in segments:
        if s["kind"] == "replace":
            corrected_terms.append(s["corrected"])
            if s.get("term"):
                dict_matched_terms.append(s["term"])
        elif s["kind"] == "insert":
            corrected_terms.append(s["corrected"])
            if s.get("term"):
                dict_matched_terms.append(s["term"])

    result["applied_terms"] = corrected_terms
    result["dict_matched_terms"] = dict_matched_terms
    return result


def _merge_adjacent_chinese(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge exactly one adjacent shared Chinese char from the following equal
    segment into each replace segment, so "包→报" + "验" becomes "包验→报验".

    Only absorbs 1 character, only from after the replace, only when the char
    is Chinese and identical on both original and corrected sides. This avoids
    swallowing unrelated adjacent words like absorbing "材" from "材料".
    """
    result: list[dict[str, Any]] = []
    for i, seg in enumerate(segments):
        if seg["kind"] == "replace" and i + 1 < len(segments) and segments[i + 1]["kind"] == "equal":
            nxt = segments[i + 1]
            if len(seg["original"]) == 1 and len(seg["corrected"]) == 1 and nxt["original"]:
                first_orig = nxt["original"][0]
                first_corr = nxt["corrected"][0]
                if '\u4e00' <= first_orig <= '\u9fff' and first_orig == first_corr:
                    seg = dict(seg)
                    seg["original"] = seg["original"] + first_orig
                    seg["corrected"] = seg["corrected"] + first_corr
                    nxt["original"] = nxt["original"][1:]
                    nxt["corrected"] = nxt["corrected"][1:]
        result.append(seg)

    return [s for s in result if s["kind"] != "equal" or s["original"]]


def _best_match_term(text: str, terms: set[str]) -> str | None:
    """Return the best-matching term from the retrieved set for a small text span."""
    text = text.strip()
    if not text:
        return None
    if text in terms:
        return text
    for t in terms:
        if t and (t in text or text in t):
            return t
    return None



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
    weighted = Counter()
    for idx, term in enumerate(raw):
        dom = term_to_domain.get(term)
        if dom:
            weighted[dom] += 1.0 / (idx + 1)
    lowered = text.lower()
    cue_hits_by_domain: dict[str, int] = {}
    for dom, cues in _DOMAIN_TEXT_CUES.items():
        hits = sum(1 for cue in cues if cue and cue in lowered)
        if hits:
            cue_hits_by_domain[dom] = hits
            weighted[dom] += 0.85 * hits
    if not weighted:
        return None, raw
    ordered = weighted.most_common(2)
    domain, score = ordered[0]
    runner_up = ordered[1][1] if len(ordered) > 1 else 0.0
    share = score / max(sum(weighted.values()), 1e-6)
    lead_ratio = score / max(runner_up, 1e-6)
    cue_hits = cue_hits_by_domain.get(domain, 0)
    # Require a stronger lead before we hard-filter retrieval by domain.
    if len(raw) >= 3 and share >= 0.68 and lead_ratio >= 1.8:
        return domain, raw
    if cue_hits > 0 and score > runner_up and share >= 0.52:
        return domain, raw
    return None, raw


def _infer_text_domain_hint(text: str) -> str | None:
    lowered = (text or "").lower()
    best_domain = None
    best_hits = 0
    for dom, cues in _DOMAIN_TEXT_CUES.items():
        hits = sum(1 for cue in cues if cue and cue in lowered)
        if hits > best_hits:
            best_domain = dom
            best_hits = hits
    return best_domain if best_hits > 0 else None


_CORRECT_SYSTEM = (
    "你是一个中文语音识别(ASR)后处理纠错器。输入是一段 ASR 初步转写，里面可能存在同音/近音导致的错别字，"
    "也可能是常见的输入法选词错误或形近字错误。你的任务是识别并修正所有明显的错误，输出修正后的完整文本。\n"
    "规则：\n"
    "1. 修正所有明显的同音/近音错字（如 包验→报验、顿构鸡→吨构机）。\n"
    "2. 优先参考候选术语列表；如果候选里没有合适词，也只能改成与原错误片段发音高度相近的中文词或短语。\n"
    "3. 不要因为上下文语义看起来顺，就把原文改成另一个发音不相近的常见词。\n"
    "4. 绝不改变原文语义、语气、标点和正常用词。拿不准的地方保持原样。\n"
    "5. 如果无法找到发音足够接近、同时语境更顺的替换，就保持原文，不要强改。\n"
    "6. 只输出修正后的完整文本，不要加任何解释、标记或注释。"
)


def _build_correct_prompt(text: str, terms: list[str], domain: str | None = None) -> str:
    term_str = "、".join(terms)
    domain_line = f"该段大致属于「{domain}」领域。\n" if domain else ""
    term_block = (
        "参考领域术语候选（优先从这里选；如果不用这里的词，也必须保持与原片段发音高度相近）："
        f"{term_str}。\n"
        if terms else ""
    )
    return (
        "下面是一段语音识别的初步转写结果，其中可能有同音/近音导致的错字。\n"
        f"{domain_line}"
        f"{term_block}"
        "请修正所有明显错字。候选术语只作参考；如果候选词和整句语义不合，就不要硬套。"
        "不要把“的、了、还、也、和、在”等正常功能词一起并入纠错片段。\n\n"
        f"初步转写：{text}"
    )


def _resolve_correction(text: str, retrieved: list[str], domain: str | None = None) -> tuple[str, str]:
    """Prefer the model's own judgment, then fall back to dictionary-guided correction."""
    freeform = _llm_correct(text, [], domain)
    freeform = _constrain_correction_to_retrieved(text, freeform, [])
    if freeform != text:
        return freeform, "model_first"

    if domain:
        semantic_retry = _llm_correct_semantic(text, domain)
        semantic_retry = _constrain_correction_to_retrieved(text, semantic_retry, [])
        if semantic_retry != text:
            return semantic_retry, "semantic_retry"

    if retrieved:
        hinted = _llm_correct(text, retrieved, domain)
        hinted = _constrain_correction_to_retrieved(text, hinted, retrieved)
        if hinted != text:
            return hinted, "dictionary_hint"

    return text, "unchanged"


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


def _llm_correct_semantic(text: str, domain: str | None = None) -> str:
    from domain_terms import llm_client  # noqa: WPS433

    domain_line = f"该段明确属于「{domain}」领域。\n" if domain else ""
    prompt = (
        "下面是一段语音识别初稿，里面可能把产品名、模型名、品牌名或专业概念听成了发音相近但语义不通的普通词。\n"
        f"{domain_line}"
        "请优先依据整句语义做纠错：如果某个词在上下文里明显突兀，而另一个发音相近的领域术语/产品名更自然，"
        "即使它不在任何候选词库里，也可以直接改成那个更合理的词。不要增加新信息，不要改动正常功能词。\n\n"
        f"初步转写：{text}"
    )
    messages = [
        {"role": "system", "content": _CORRECT_SYSTEM},
        {"role": "user", "content": prompt},
    ]
    reply = llm_client.chat(messages, max_tokens=1500, temperature=0.0)
    cleaned = reply.strip().strip("`").strip()
    return cleaned or text


def _best_candidate_anchor(text: str, terms: set[str]) -> str | None:
    text = text.strip()
    if not text:
        return None
    if text in terms:
        return text
    for term in terms:
        if term and (text in term or term in text):
            return term
    return None


def _pinyin_similarity(left: str, right: str) -> float:
    from pypinyin import lazy_pinyin  # noqa: WPS433

    left_key = lazy_pinyin(left, errors="default")
    right_key = lazy_pinyin(right, errors="default")
    if not left_key or not right_key:
        return 0.0
    return difflib.SequenceMatcher(None, left_key, right_key, autojunk=False).ratio()


def _is_phonetically_plausible(old: str, new: str) -> bool:
    old = old.strip()
    new = new.strip()
    if not old or not new:
        return False
    if abs(len(old) - len(new)) > 1:
        return False
    return _pinyin_similarity(old, new) >= 0.5


def _shared_chinese_suffix(text: str) -> str:
    suffix = []
    for ch in text:
        if '\u4e00' <= ch <= '\u9fff':
            suffix.append(ch)
        else:
            break
    return "".join(suffix[:1])


def _constrain_correction_to_retrieved(original: str, corrected: str, retrieved: list[str]) -> str:
    """Keep only edits that are retrieved terms or remain phonetically close to the source."""
    if not corrected or corrected == original:
        return corrected or original

    retrieved_set = {term.strip() for term in retrieved if term and term.strip()}

    pieces: list[str] = []
    opcodes = difflib.SequenceMatcher(None, original, corrected, autojunk=False).get_opcodes()
    for index, (tag, i1, i2, j1, j2) in enumerate(opcodes):
        old = original[i1:i2]
        new = corrected[j1:j2]

        if tag == "equal":
            pieces.append(old)
            continue

        if tag == "delete":
            pieces.append(old)
            continue

        anchor = _best_candidate_anchor(new, retrieved_set)
        plausible = _is_phonetically_plausible(old, new)
        if not plausible and tag == "replace" and index + 1 < len(opcodes):
            next_tag, ni1, ni2, nj1, nj2 = opcodes[index + 1]
            if next_tag == "equal":
                shared_old = original[ni1:ni2]
                shared_new = corrected[nj1:nj2]
                if shared_old == shared_new:
                    suffix = _shared_chinese_suffix(shared_old)
                    if suffix:
                        plausible = _is_phonetically_plausible(old + suffix, new + suffix)

        if anchor is not None or plausible:
            pieces.append(new)
            continue

        pieces.append(old)

    return "".join(pieces)

# ---------------------------------------------------------------------------
# TTS pipeline: domain terms → LLM sentences → edge-tts audio → JSON manifest
# ---------------------------------------------------------------------------
_SENTENCE_SYSTEM = (
    "你是中文语料生成器。给定一个中文专业术语，生成 3 句自然流畅的中文句子，每句一行，要求：\\n"
    "1. 每句必须在语义上自然包含该术语，不能生硬拼接。\\n"
    "2. 每句长度 12-30 字，适合语音合成朗读。\\n"
    "3. 3 句的语境尽量不同（如一句操作说明、一句行业对话、一句新闻报道），覆盖不同使用场景。\\n"
    "只输出 3 句话，每句一行，不要编号、不要引号、不要任何解释。"
)

_ZH_VOICES = [
    "zh-CN-XiaoxiaoNeural",   # Female, 标准女声
    "zh-CN-XiaoyiNeural",     # Female
    "zh-CN-YunjianNeural",    # Male
    "zh-CN-YunxiNeural",      # Male, 标准男声
    "zh-CN-YunxiaNeural",     # Male
    "zh-CN-YunyangNeural",    # Male, 新闻播报风格
]


def list_tts_voices() -> list[dict[str, str]]:
    """Return available Chinese TTS voices with labels."""
    labels = {
        "zh-CN-XiaoxiaoNeural": "晓晓（女声·标准）",
        "zh-CN-XiaoyiNeural": "晓伊（女声）",
        "zh-CN-YunjianNeural": "云健（男声）",
        "zh-CN-YunxiNeural": "云希（男声·标准）",
        "zh-CN-YunxiaNeural": "云夏（男声）",
        "zh-CN-YunyangNeural": "云扬（男声·新闻）",
    }
    return [{"id": v, "label": labels.get(v, v)} for v in _ZH_VOICES]


def _generate_one_sentence(term: str, domain: str | None = None) -> str | None:
    """Generate a natural sentence containing the term using LLM."""
    _ensure_importable()
    from domain_terms import llm_client  # noqa: WPS433

    domain_hint = f"该术语属于「{domain}」领域。" if domain else ""
    messages = [
        {"role": "system", "content": _SENTENCE_SYSTEM},
        {"role": "user", "content": f"术语：{term}\n{domain_hint}"},
    ]
    try:
        reply = llm_client.chat(messages, max_tokens=200, temperature=0.7)
    except Exception as exc:
        print(f"[TTS] LLM sentence gen failed for '{term}': {exc}", flush=True)
        return None
    sentence = reply.strip().strip("""'"''「」『』""")
    return sentence if term in sentence else None


def _fallback_sentences(term: str, domain: str | None = None, count: int = 3) -> list[str]:
    domain_prefix = f"{domain}领域中，" if domain else ""
    base = [
        f"{domain_prefix}请重点关注{term}相关要求。",
        f"业务办理过程中需要核对{term}信息。",
        f"系统已新增{term}的处理说明。",
    ]
    return base[: max(0, count)]


def _generate_sentences(term: str, domain: str | None = None, count: int = 3) -> list[str]:
    """Generate up to ``count`` unique sentences containing the term."""
    target = max(0, count)
    if target == 0:
        return []

    sentences: list[str] = []
    seen: set[str] = set()
    max_attempts = max(target * 3, target)

    for _ in range(max_attempts):
        if len(sentences) >= target:
            break
        sentence = _generate_one_sentence(term, domain)
        if not sentence:
            continue
        normalized = sentence.strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        sentences.append(normalized)

    if len(sentences) < target:
        for sentence in _fallback_sentences(term, domain, count=target):
            if sentence in seen:
                continue
            seen.add(sentence)
            sentences.append(sentence)
            if len(sentences) >= target:
                break

    return sentences


async def _synthesize_one(sentence: str, output_path: str, voice: str, retries: int = 3) -> dict[str, Any]:
    """Synthesize one sentence with retry on network errors."""
    import asyncio
    import edge_tts

    last_error = None
    for attempt in range(retries):
        try:
            comm = edge_tts.Communicate(sentence, voice)
            await asyncio.wait_for(comm.save(output_path), timeout=30.0)
            size = os.path.getsize(output_path) if os.path.exists(output_path) else 0
            if size > 0:
                return {"ok": True, "audio_file": output_path, "size_bytes": size}
            last_error = "empty output"
        except asyncio.TimeoutError:
            last_error = "timeout (30s)"
        except Exception as exc:
            last_error = str(exc)
        if attempt < retries - 1:
            await asyncio.sleep(1.5 * (attempt + 1))  # backoff: 1.5s, 3s, 4.5s
    return {"ok": False, "error": last_error or "unknown"}


def _batch_synthesize(tasks: list[tuple[int, int, str, str, str]], concurrency: int = 3) -> dict[tuple[int, int], dict[str, Any]]:
    """Run all TTS tasks in a single event loop with concurrency control + retry.

    Args:
        tasks: list of (item_idx, sent_idx, sentence, audio_path, voice)
        concurrency: max concurrent TTS calls

    Returns:
        {(item_idx, sent_idx): result_dict}
    """
    import asyncio

    async def _run():
        sem = asyncio.Semaphore(concurrency)
        indexed_tasks = [((i, si), sent, apath, voice) for i, si, sent, apath, voice in tasks]

        async def _one(idx: tuple[int, int], sent: str, apath: str, voice: str):
            async with sem:
                return idx, await _synthesize_one(sent, apath, voice)

        coros = [_one(idx, sent, apath, voice) for idx, sent, apath, voice in indexed_tasks]
        results = await asyncio.gather(*coros, return_exceptions=True)
        out: dict[tuple[int, int], dict[str, Any]] = {}
        for task, res in zip(indexed_tasks, results):
            idx, _, _, _ = task
            if isinstance(res, BaseException):
                out[idx] = {"ok": False, "error": str(res) or res.__class__.__name__}
                continue
            idx, r = res
            out[idx] = r
        return out

    return asyncio.run(_run())


def _term_final_score(item: dict[str, Any]) -> float:
    return float((item.get("auto_meta") or {}).get("final_score") or 0.0)


def _select_terms_for_tts(items: list[dict[str, Any]], per_domain: int, rng: random.Random | None = None) -> list[dict[str, Any]]:
    if per_domain <= 0:
        return list(items)

    rng = rng or random.Random()
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        grouped.setdefault(item.get("domain", ""), []).append(item)

    selected: list[dict[str, Any]] = []
    for domain in sorted(grouped):
        domain_items = sorted(grouped[domain], key=_term_final_score, reverse=True)
        if not domain_items:
            continue
        top_score = _term_final_score(domain_items[0])
        score_floor = max(0.55, top_score - 0.12)
        high_pool = [item for item in domain_items if _term_final_score(item) >= score_floor]
        if len(high_pool) < per_domain:
            high_pool = domain_items[:max(per_domain * 3, 6)]
        take = min(per_domain, len(high_pool))
        if take <= 0:
            continue
        selected.extend(rng.sample(high_pool, k=take))
    return selected


def expand_terms_to_audio(
    domains: list[str] | None = None,
    per_domain: int = 0,
    output_dir: str | None = None,
    voice: str = "zh-CN-XiaoxiaoNeural",
    concurrency: int = 4,
) -> dict[str, Any]:
    """Master pipeline: domain terms → LLM sentences → TTS audio → JSON manifest.

    Args:
        domains: Domain names to pull terms from. None or empty = all domains.
        per_domain: Max terms per domain. 0 = all terms.
        output_dir: Where to write audio files. Defaults to workspace/tts_output/.
        voice: edge-tts voice ShortName.
        concurrency: Max parallel TTS calls.

    Returns:
        JSON-serializable manifest dict with per-term entries.
    """
    import datetime
    import hashlib
    import re
    import time

    try:
        dic = _load_dictionary()
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    # Collect terms
    domain_set = set(domains) if domains else None
    terms_by_domain: dict[str, list[dict[str, Any]]] = {}
    for t in dic.terms:
        d = t.get("domain", "")
        if domain_set and d not in domain_set:
            continue
        terms_by_domain.setdefault(d, []).append(t)

    all_items: list[dict[str, Any]] = []
    for items in terms_by_domain.values():
        all_items.extend(items)
    selected = _select_terms_for_tts(all_items, per_domain=per_domain)

    if not selected:
        return {"ok": True, "total_terms": 0, "items": [], "note": "没有匹配的术语"}

    # Set up output directory
    out = Path(output_dir or os.path.join(os.path.dirname(str(dic.path)), "tts_output"))
    out.mkdir(parents=True, exist_ok=True)

    # Step 1: Generate sentences (sequential, LLM calls are the bottleneck anyway)
    t0 = time.perf_counter()
    items: list[dict[str, Any]] = []
    total_sentence_ok = 0
    for t in selected:
        term = t.get("term", "")
        domain = t.get("domain", "")
        sentences = _generate_sentences(term, domain, count=3)
        safe_term = re.sub(r'[\\/:*?"<>|]', '_', term)
        file_stem = f"{safe_term}_{hashlib.md5(term.encode()).hexdigest()[:6]}"
        audio_files: list[str] = []
        for si in range(3):
            audio_files.append(str(out / f"{file_stem}_{si}.mp3") if si > 0 else str(out / f"{file_stem}.mp3"))
        n_ok_sents = len(sentences)
        total_sentence_ok += n_ok_sents
        items.append({
            "term": term,
            "domain": domain,
            "pinyin": t.get("pinyin", ""),
            "final_score": (t.get("auto_meta") or {}).get("final_score"),
            "sentences": sentences,
            "audio_files": audio_files,
            "audio_results": [{"ok": False} for _ in range(3)],
            "ok": False,
        })

    # Step 2: Batch synthesize with retry and concurrency control
    synth_tasks = [(i, si, sent, items[i]["audio_files"][si], voice)
                   for i, item in enumerate(items)
                   for si, sent in enumerate(item["sentences"])
                   if si < len(item["audio_files"])]
    tts_concurrency = max(1, min(concurrency, 3))
    results = _batch_synthesize(synth_tasks, concurrency=tts_concurrency)

    for (i, si), r in results.items():
        items[i]["audio_results"][si] = {
            "ok": r.get("ok", False),
            "audio_file": items[i]["audio_files"][si],
            "size_bytes": r.get("size_bytes"),
            "error": r.get("error"),
        }

    for item in items:
        n_audio_ok = sum(1 for ar in item["audio_results"] if ar.get("ok"))
        item["ok"] = n_audio_ok > 0
        item["n_audio_ok"] = n_audio_ok

    elapsed = round(time.perf_counter() - t0, 1)
    total_audio_ok = sum(it.get("n_audio_ok", 0) for it in items)

    manifest = {
        "generated_at": datetime.datetime.now().isoformat(),
        "total_terms": len(items),
        "sentences_generated": total_sentence_ok,
        "audio_files_ok": total_audio_ok,
        "selection_mode": "all_terms" if per_domain <= 0 else "high_score_random_pool",
        "output_dir": str(out),
        "voice": voice,
        "elapsed_sec": elapsed,
        "items": items,
    }
    # Write manifest to output dir
    manifest_path = out / "tts_manifest.json"
    import json

    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    return {"ok": True, **manifest, "manifest_file": str(manifest_path)}


def expand_selected_terms_to_audio(
    terms: list[str],
    output_dir: str | None = None,
    voice: str = "zh-CN-XiaoxiaoNeural",
    concurrency: int = 4,
) -> dict[str, Any]:
    """Generate TTS for a specific list of terms (not domain-based).

    Looks up each term in the dictionary to get domain/score context, then
    runs the same sentence→audio pipeline.
    """
    import datetime
    import hashlib
    import json
    import re
    import time

    terms = [t.strip() for t in terms if t and t.strip()]
    if not terms:
        return {"ok": False, "error": "术语列表为空"}

    try:
        dic = _load_dictionary()
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    # Build lookup: term → dict entry
    term_map: dict[str, dict[str, Any]] = {}
    for t in dic.terms:
        tm = t.get("term", "")
        if tm in terms:
            term_map[tm] = t

    out = Path(output_dir or os.path.join(os.path.dirname(str(dic.path)), "tts_output"))
    out.mkdir(parents=True, exist_ok=True)

    t0 = time.perf_counter()
    items: list[dict[str, Any]] = []
    total_sentence_ok = 0

    for term in terms:
        entry = term_map.get(term, {})
        domain = entry.get("domain", "")
        sentences = _generate_sentences(term, domain, count=3)
        safe_term = re.sub(r'[\\/:*?"<>|]', '_', term)
        file_stem = f"{safe_term}_{hashlib.md5(term.encode()).hexdigest()[:6]}"
        audio_files: list[str] = []
        for si in range(3):
            audio_files.append(str(out / f"{file_stem}_{si}.mp3") if si > 0 else str(out / f"{file_stem}.mp3"))
        n_ok_sents = len(sentences)
        total_sentence_ok += n_ok_sents
        items.append({
            "term": term,
            "domain": domain,
            "pinyin": entry.get("pinyin", ""),
            "final_score": (entry.get("auto_meta") or {}).get("final_score"),
            "sentences": sentences,
            "audio_files": audio_files,
            "audio_results": [{"ok": False} for _ in range(3)],
            "ok": False,
        })

    synth_tasks = [(i, si, sent, items[i]["audio_files"][si], voice)
                   for i, item in enumerate(items)
                   for si, sent in enumerate(item["sentences"])
                   if si < len(item["audio_files"])]
    tts_concurrency = max(1, min(concurrency, 3))
    results = _batch_synthesize(synth_tasks, concurrency=tts_concurrency)

    for (i, si), r in results.items():
        items[i]["audio_results"][si] = {
            "ok": r.get("ok", False),
            "audio_file": items[i]["audio_files"][si],
            "size_bytes": r.get("size_bytes"),
            "error": r.get("error"),
        }

    for item in items:
        n_audio_ok = sum(1 for ar in item["audio_results"] if ar.get("ok"))
        item["ok"] = n_audio_ok > 0
        item["n_audio_ok"] = n_audio_ok

    elapsed = round(time.perf_counter() - t0, 1)
    total_audio_ok = sum(it.get("n_audio_ok", 0) for it in items)

    manifest = {
        "generated_at": datetime.datetime.now().isoformat(),
        "total_terms": len(items),
        "sentences_generated": total_sentence_ok,
        "audio_files_ok": total_audio_ok,
        "output_dir": str(out),
        "voice": voice,
        "elapsed_sec": elapsed,
        "items": items,
    }
    manifest_path = out / "tts_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, **manifest, "manifest_file": str(manifest_path)}
