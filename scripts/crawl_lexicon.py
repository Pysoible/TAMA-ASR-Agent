#!/usr/bin/env python3
"""Crawl configured public pages and build a domain lexicon for ASR work.

The crawler is intentionally conservative: it only fetches URLs listed in the
config file, extracts candidate terms, keeps source evidence, and writes
reviewable JSONL/CSV outputs.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import itertools
import json
import re
import sys
import time
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Iterable

import requests
from bs4 import BeautifulSoup


DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; ASR-Lexicon-Crawler/0.1; +local-research)"
}

STOP_TERMS = {
    "主要统计指标解释",
    "中国政府网",
    "首页",
    "政策",
    "最新",
    "来源",
    "字号",
    "打印",
    "收藏",
    "留言",
    "默认",
    "大",
    "中",
    "小",
    "无障碍",
    "电脑版",
    "客户端",
    "小程序",
    "微信",
    "微博",
    "邮箱",
    "登录",
    "退出",
    "注册",
    "政务",
    "公开目录",
    "法规规章",
    "部门规章",
    "个人中心",
    "中央",
    "法规管理",
    "组织机构和章程",
    "法规规定的机构名称",
}

ORG_SUFFIX_RE = re.compile(
    r"(部|委员会|总局|署|局|厅|办公室|研究室|中心|院|社|台|行|会|机关|机构)$"
)

TERM_LINE_RE = re.compile(
    r"^([\u4e00-\u9fffA-Za-z0-9（）()·&\-—/]{2,32}?)(?:\s*)(是指|指|即|包括)(.+)$"
)

NOISE_PREFIX_RE = re.compile(
    r"^(不|且|与|但|按|按照|由|为|将|在|其中|以及|和|或|或者|可|应|应当|"
    r"需要|具有|有|无|因|如|其|来源于|主要包括|包括|县级以上|本篇涉及)"
)

NOISE_CONTAINS = (
    "不超过",
    "不得",
    "不予",
    "予以",
    "不作为",
    "不享受",
    "不适宜",
    "应提交",
    "负责",
    "报送",
    "书面通知",
    "收到的",
    "所确定",
    "签署的",
    "主要统计",
    "视力保护色",
    "运行中心版权",
    "根据《",
    "法规规定",
    "设立及经营活动",
    "组织机构和章程",
)

COMMON_ALIASES = {
    "中华人民共和国住房和城乡建设部": ["住房和城乡建设部", "住建部"],
    "中华人民共和国人力资源和社会保障部": ["人力资源和社会保障部", "人社部"],
    "中华人民共和国工业和信息化部": ["工业和信息化部", "工信部"],
    "中华人民共和国国家发展和改革委员会": ["国家发展和改革委员会", "发改委"],
    "中华人民共和国自然资源部": ["自然资源部"],
    "中华人民共和国生态环境部": ["生态环境部"],
    "中华人民共和国农业农村部": ["农业农村部"],
    "中华人民共和国应急管理部": ["应急管理部"],
    "国家市场监督管理总局": ["市场监管总局", "市监总局"],
    "国家医疗保障局": ["医保局"],
    "国家税务总局": ["税务总局"],
    "国家统计局": ["统计局"],
    "国家信访局": ["信访局"],
    "国家知识产权局": ["知识产权局"],
    "国家药品监督管理局": ["药监局"],
    "国务院国有资产监督管理委员会": ["国务院国资委", "国资委"],
    "公务员职务与职级并行规定": ["职务与职级并行规定"],
    "广播电视节目制作经营许可证": ["节目制作经营许可证"],
}


@dataclass
class Source:
    name: str
    url: str
    domain: str
    subdomain: str
    source_type: str
    priority: str = "medium"
    delay_seconds: float = 0.5
    include_terms: list[str] = field(default_factory=list)


@dataclass
class PageText:
    source: Source
    title: str
    text: str
    content_type: str
    status_code: int
    error: str | None = None


@dataclass
class Candidate:
    term: str
    domain: str
    subdomain: str
    term_type: str
    definition: str = ""
    aliases: list[str] = field(default_factory=list)
    source_name: str = ""
    source_url: str = ""
    source_title: str = ""
    evidence: str = ""
    extraction_method: str = ""
    priority: str = "medium"
    asr_weight: float = 0.6


def normalize_space(value: str) -> str:
    return re.sub(r"\s+", " ", value.replace("\u3000", " ")).strip()


def normalize_term(term: str) -> str:
    term = normalize_space(term)
    term = term.strip(" \t\r\n:：；;，,。.!！?？、|-—")
    term = term.lstrip("）)")
    term = term.replace("（ ", "（").replace(" ）", "）")
    return term


def is_valid_term(term: str) -> bool:
    term = normalize_term(term)
    if not term or term in STOP_TERMS:
        return False
    if len(term) < 2 or len(term) > 32:
        return False
    if not re.search(r"[\u4e00-\u9fff]", term):
        return False
    if re.fullmatch(r"[\d.()%％\-—]+", term):
        return False
    if re.search(r"[。！？!?；;：:]", term):
        return False
    if term.startswith(("第", "（", "(", "根据", "来源", "分享到", "视力保护色")):
        return False
    if "http" in term.lower() or "www" in term.lower():
        return False
    return True


def looks_like_sentence_fragment(term: str) -> bool:
    if NOISE_PREFIX_RE.search(term):
        return True
    if term.endswith("的机构"):
        return True
    if any(fragment in term for fragment in NOISE_CONTAINS):
        return True
    if "指" in term and not term.endswith(("指标", "指挥")):
        return True
    if len(term) > 18 and re.search(r"(进行|取得|提交|提供|确定|享受|设置|晋升|办理|申请|设立)", term):
        return True
    return False


def term_id(domain: str, term: str) -> str:
    raw = f"{domain}:{term}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:16]


def to_pinyin(term: str) -> str:
    try:
        from pypinyin import Style, lazy_pinyin  # type: ignore
    except Exception:
        return ""
    syllables = lazy_pinyin(term, style=Style.NORMAL, errors=lambda chars: [chars])
    syllables = [
        syllable
        for syllable in syllables
        if re.search(r"[\u4e00-\u9fffA-Za-z0-9]", syllable)
    ]
    return " ".join(syllables)


def fetch_page(source: Source, timeout: int = 45) -> PageText:
    last_error: Exception | None = None
    for _ in range(2):
        try:
            response = requests.get(
                source.url,
                headers=DEFAULT_HEADERS,
                timeout=timeout,
            )
            response.raise_for_status()
            content_type = response.headers.get("content-type", "")
            if "pdf" in content_type.lower() or source.url.lower().endswith(".pdf"):
                text, title = extract_pdf(response.content, source.url)
            else:
                response.encoding = response.apparent_encoding or response.encoding
                title, text = extract_html(response.text)
            return PageText(
                source=source,
                title=title,
                text=text,
                content_type=content_type,
                status_code=response.status_code,
            )
        except Exception as exc:  # noqa: BLE001 - report and continue per source
            last_error = exc
            time.sleep(0.8)
    try:
        raise last_error or RuntimeError("unknown fetch error")
    except Exception as exc:  # noqa: BLE001 - report and continue per source
        return PageText(
            source=source,
            title="",
            text="",
            content_type="",
            status_code=0,
            error=str(exc),
        )


def extract_html(html: str) -> tuple[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    title = soup.title.get_text(strip=True) if soup.title else ""
    lines = [
        normalize_space(line)
        for line in soup.get_text("\n").splitlines()
        if normalize_space(line)
    ]
    return title, "\n".join(lines)


def extract_pdf(data: bytes, url: str) -> tuple[str, str]:
    try:
        from pypdf import PdfReader  # type: ignore
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            f"PDF source requires pypdf. Install it or replace this URL: {url}"
        ) from exc

    reader = PdfReader(BytesIO(data))
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    return Path(url).name, text


def make_candidate(
    term: str,
    page: PageText,
    term_type: str,
    definition: str = "",
    evidence: str = "",
    method: str = "",
) -> Candidate | None:
    term = normalize_term(term)
    if not is_valid_term(term):
        return None
    if term_type != "policy_document_or_certificate" and looks_like_sentence_fragment(term):
        return None
    aliases = infer_aliases(term)
    weight = 0.88 if page.source.priority == "high" else 0.72
    return Candidate(
        term=term,
        domain=page.source.domain,
        subdomain=page.source.subdomain,
        term_type=term_type,
        definition=normalize_space(definition)[:240],
        aliases=aliases,
        source_name=page.source.name,
        source_url=page.source.url,
        source_title=page.title,
        evidence=normalize_space(evidence or definition or term)[:240],
        extraction_method=method,
        priority=page.source.priority,
        asr_weight=weight,
    )


def infer_aliases(term: str) -> list[str]:
    aliases = list(COMMON_ALIASES.get(term, []))
    if term.startswith("中华人民共和国") and len(term) > 10:
        aliases.append(term.replace("中华人民共和国", "", 1))
    if term.startswith("国家") and term.endswith("局") and len(term) <= 14:
        aliases.append(term[2:])
    seen: set[str] = set()
    clean_aliases: list[str] = []
    for alias in aliases:
        alias = normalize_term(alias)
        if alias and alias != term and alias not in seen:
            clean_aliases.append(alias)
            seen.add(alias)
    return clean_aliases


def extract_definition_pairs(page: PageText) -> list[Candidate]:
    candidates: list[Candidate] = []
    lines = [normalize_space(line) for line in page.text.splitlines() if normalize_space(line)]

    for idx, line in enumerate(lines):
        match = TERM_LINE_RE.match(line)
        if match:
            term, marker, definition = match.groups()
            candidate = make_candidate(
                term,
                page,
                term_type="definition_term",
                definition=marker + definition,
                evidence=line,
                method="same_line_definition",
            )
            if candidate:
                candidates.append(candidate)

        if idx + 1 < len(lines) and re.match(r"^(是指|指|即)", lines[idx + 1]):
            definition_lines = [lines[idx + 1]]
            for extra in lines[idx + 2 : idx + 5]:
                if is_valid_term(extra):
                    break
                if len(normalize_space("".join(definition_lines))) > 220:
                    break
                definition_lines.append(extra)
            definition = "".join(definition_lines)
            candidate = make_candidate(
                line,
                page,
                term_type="definition_term",
                definition=definition,
                evidence=f"{line} {definition}",
                method="next_line_definition",
            )
            if candidate:
                candidates.append(candidate)

    return candidates


def extract_government_orgs(page: PageText) -> list[Candidate]:
    candidates: list[Candidate] = []
    lines = [normalize_term(line) for line in page.text.splitlines() if normalize_term(line)]
    for line in lines:
        if not is_valid_term(line):
            continue
        if "（由" in line:
            line = line.split("（由", 1)[0]
        if any(block in line for block in ("加挂", "对外保留", "列入", "负责", "领导下")):
            continue
        if ORG_SUFFIX_RE.search(line) or line in COMMON_ALIASES:
            candidate = make_candidate(
                line,
                page,
                term_type="government_institution",
                evidence=line,
                method="organization_suffix",
            )
            if candidate:
                candidates.append(candidate)
    return candidates


def split_enumeration(value: str) -> Iterable[str]:
    value = re.sub(r"[（）()一二三四五六七八九十\d]+[、.．]", "、", value)
    for part in re.split(r"[、，,；;]", value):
        part = normalize_term(part)
        part = re.split(r"(等|及其他|以及其他)", part, maxsplit=1)[0]
        part = re.sub(r"^(其中|以及|和|及|或|等)", "", part)
        part = normalize_term(part)
        if part:
            yield part


def extract_configured_terms(page: PageText) -> list[Candidate]:
    candidates: list[Candidate] = []
    compact_text = re.sub(r"\s+", "", page.text)
    for term in page.source.include_terms:
        if term and term in compact_text:
            candidate = make_candidate(
                term,
                page,
                term_type="configured_page_term",
                evidence=term,
                method="configured_term_present_in_page",
            )
            if candidate:
                candidates.append(candidate)
    return candidates


def extract_policy_terms(page: PageText) -> list[Candidate]:
    candidates: list[Candidate] = []
    flat_text = re.sub(r"\s+", "", page.text)

    for title in re.findall(r"《([^》]{2,32})》", flat_text):
        candidate = make_candidate(
            title,
            page,
            term_type="policy_document_or_certificate",
            evidence=f"《{title}》",
            method="book_title",
        )
        if candidate:
            candidates.append(candidate)

    for match in re.finditer(
        r"(?:分为|包括|具体包括|从事|具备下列条件|包括以下行业投资)[:：]?([^。；]{4,140})",
        flat_text,
    ):
        for term in split_enumeration(match.group(1)):
            candidate = make_candidate(
                term,
                page,
                term_type="policy_enumeration_term",
                evidence=match.group(0),
                method="policy_enumeration",
            )
            if candidate:
                candidates.append(candidate)

    return candidates


def extract_terms(page: PageText) -> list[Candidate]:
    source_type = page.source.source_type
    candidates: list[Candidate] = []
    if source_type in {"stats_glossary", "definition_glossary"}:
        candidates.extend(extract_definition_pairs(page))
        candidates.extend(extract_configured_terms(page))
    elif source_type == "gov_org":
        candidates.extend(extract_government_orgs(page))
        candidates.extend(extract_configured_terms(page))
    elif source_type == "policy_terms":
        candidates.extend(extract_definition_pairs(page))
        candidates.extend(extract_policy_terms(page))
        candidates.extend(extract_configured_terms(page))
    else:
        candidates.extend(extract_definition_pairs(page))
        candidates.extend(extract_policy_terms(page))
        candidates.extend(extract_configured_terms(page))
    return candidates


def dedupe(candidates: Iterable[Candidate]) -> list[Candidate]:
    merged: dict[tuple[str, str], Candidate] = {}
    for candidate in candidates:
        key = (candidate.domain, candidate.term)
        if key not in merged:
            merged[key] = candidate
            continue
        current = merged[key]
        current.aliases = sorted(set(current.aliases + candidate.aliases))
        if not current.definition and candidate.definition:
            current.definition = candidate.definition
        if current.source_url != candidate.source_url and candidate.source_url not in current.source_url:
            current.source_url += f" | {candidate.source_url}"
            current.source_name += f" | {candidate.source_name}"
        current.asr_weight = max(current.asr_weight, candidate.asr_weight)
        if current.priority != "high" and candidate.priority == "high":
            current.priority = "high"
    return sorted(merged.values(), key=lambda item: (item.domain, item.term))


def candidate_to_record(candidate: Candidate, generated_at: str) -> dict:
    return {
        "term_id": term_id(candidate.domain, candidate.term),
        "term": candidate.term,
        "domain": candidate.domain,
        "subdomain": candidate.subdomain,
        "term_type": candidate.term_type,
        "aliases": candidate.aliases,
        "pinyin": to_pinyin(candidate.term),
        "definition": candidate.definition,
        "confusable_terms": [],
        "example_sentences": [],
        "priority": candidate.priority,
        "asr_weight": round(candidate.asr_weight, 2),
        "source_name": candidate.source_name,
        "source_url": candidate.source_url,
        "source_title": candidate.source_title,
        "evidence": candidate.evidence,
        "extraction_method": candidate.extraction_method,
        "review_status": "candidate",
        "generated_at": generated_at,
    }


def write_outputs(records: list[dict], pages: list[PageText], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)

    generated_at = records[0]["generated_at"] if records else dt.datetime.now().isoformat()
    domain_counts: dict[str, int] = {}
    for record in records:
        domain_counts[record["domain"]] = domain_counts.get(record["domain"], 0) + 1

    sources = []
    for page in pages:
        sources.append(
            {
                "name": page.source.name,
                "url": page.source.url,
                "domain": page.source.domain,
                "status_code": page.status_code,
                "content_type": page.content_type,
                "title": page.title,
                "text_length": len(page.text),
                "error": page.error,
            }
        )

    metadata = {
        "schema_version": "1.0",
        "generated_at": generated_at,
        "record_count": len(records),
        "domain_counts": domain_counts,
        "source_count": len(pages),
        "fields": {
            "term": "标准词",
            "aliases": "别名、简称、口语说法",
            "domain": "领域",
            "subdomain": "子领域",
            "term_type": "词条类型",
            "definition": "来源页面抽取或配置的释义",
            "confusable_terms": "易混词，后续人工补充",
            "example_sentences": "扩句或人工补充样例，后续生成",
            "asr_weight": "ASR 热词/RAG 初始权重",
            "review_status": "candidate 表示候选词，需人工审核",
        },
    }
    dictionary = {
        "metadata": metadata,
        "sources": sources,
        "terms": records,
    }
    (out_dir / "term_dictionary.json").write_text(
        json.dumps(dictionary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    report = metadata | {"sources": sources}
    (out_dir / "crawl_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def load_sources(config_path: Path) -> list[Source]:
    data = json.loads(config_path.read_text(encoding="utf-8"))
    sources = []
    for item in data["sources"]:
        sources.append(Source(**item))
    return sources


def load_seed_candidates(seed_path: Path) -> list[Candidate]:
    if not seed_path.exists():
        return []

    data = json.loads(seed_path.read_text(encoding="utf-8"))
    candidates: list[Candidate] = []
    for group in data.get("groups", []):
        domain = group["domain"]
        subdomain = group.get("subdomain", "")
        default_type = group.get("term_type", "domain_seed_term")
        default_priority = group.get("priority", "medium")
        default_weight = float(group.get("asr_weight", 0.78))
        source_name = group.get("source_name", "领域种子词")
        source_url = group.get("source_url", "")
        for item in group.get("terms", []):
            if isinstance(item, str):
                term = item
                aliases: list[str] = []
                term_type = default_type
                priority = default_priority
                weight = default_weight
                definition = ""
            else:
                term = item["term"]
                aliases = item.get("aliases", [])
                term_type = item.get("term_type", default_type)
                priority = item.get("priority", default_priority)
                weight = float(item.get("asr_weight", default_weight))
                definition = item.get("definition", "")
            term = normalize_term(term)
            if not is_valid_term(term):
                continue
            inferred = infer_aliases(term)
            aliases = sorted({normalize_term(alias) for alias in aliases + inferred if normalize_term(alias)})
            candidates.append(
                Candidate(
                    term=term,
                    domain=domain,
                    subdomain=subdomain,
                    term_type=term_type,
                    definition=definition,
                    aliases=[alias for alias in aliases if alias != term],
                    source_name=source_name,
                    source_url=source_url,
                    source_title=source_name,
                    evidence=term,
                    extraction_method="seed_terms_json",
                    priority=priority,
                    asr_weight=weight,
                )
            )
    return candidates


def load_pattern_candidates(pattern_path: Path) -> list[Candidate]:
    if not pattern_path.exists():
        return []

    data = json.loads(pattern_path.read_text(encoding="utf-8"))
    candidates: list[Candidate] = []
    for group in data.get("groups", []):
        domain = group["domain"]
        subdomain = group.get("subdomain", "")
        term_type = group.get("term_type", "pattern_generated_term")
        priority = group.get("priority", "medium")
        weight = float(group.get("asr_weight", 0.74))
        source_name = group.get("source_name", "规则扩展词")
        source_url = group.get("source_url", "")
        slots = group.get("slots", {})
        templates = group.get("templates", [])

        for template in templates:
            names = re.findall(r"{([^{}]+)}", template)
            if not names:
                continue
            values = [slots.get(name, []) for name in names]
            if any(not value for value in values):
                continue
            for combination in itertools.product(*values):
                by_name = dict(zip(names, combination))
                if by_name.get("object") and by_name.get("object") == by_name.get("action"):
                    continue
                if by_name.get("matter") and by_name.get("matter") == by_name.get("action"):
                    continue
                term = template
                for name, value in zip(names, combination):
                    term = term.replace("{" + name + "}", value)
                term = normalize_term(term)
                if not is_valid_term(term):
                    continue
                candidates.append(
                    Candidate(
                        term=term,
                        domain=domain,
                        subdomain=subdomain,
                        term_type=term_type,
                        definition="",
                        aliases=infer_aliases(term),
                        source_name=source_name,
                        source_url=source_url,
                        source_title=source_name,
                        evidence=template,
                        extraction_method="pattern_generation",
                        priority=priority,
                        asr_weight=weight,
                    )
                )
    return candidates


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config/lexicon_sources.json", help="Source config JSON")
    parser.add_argument("--seed-config", default="config/lexicon_seed_terms.json", help="Seed terms JSON")
    parser.add_argument("--pattern-config", default="config/lexicon_patterns.json", help="Pattern expansion JSON")
    parser.add_argument("--out-dir", default="lexicon", help="Output directory")
    parser.add_argument("--limit", type=int, default=0, help="Only crawl the first N sources")
    args = parser.parse_args()

    config_path = Path(args.config)
    out_dir = Path(args.out_dir)
    sources = load_sources(config_path)
    if args.limit:
        sources = sources[: args.limit]

    pages: list[PageText] = []
    all_candidates: list[Candidate] = []
    seed_candidates = load_seed_candidates(Path(args.seed_config))
    pattern_candidates = load_pattern_candidates(Path(args.pattern_config))
    all_candidates.extend(seed_candidates)
    all_candidates.extend(pattern_candidates)
    if seed_candidates:
        print(f"loaded {len(seed_candidates)} seed candidates from {args.seed_config}", file=sys.stderr)
    if pattern_candidates:
        print(f"loaded {len(pattern_candidates)} pattern candidates from {args.pattern_config}", file=sys.stderr)
    for idx, source in enumerate(sources, start=1):
        print(f"[{idx}/{len(sources)}] fetching {source.name}: {source.url}", file=sys.stderr)
        page = fetch_page(source)
        pages.append(page)
        if page.error:
            print(f"  ! failed: {page.error}", file=sys.stderr)
        else:
            candidates = extract_terms(page)
            all_candidates.extend(candidates)
            print(f"  + {len(candidates)} candidates from {len(page.text)} chars", file=sys.stderr)
        if source.delay_seconds:
            time.sleep(source.delay_seconds)

    generated_at = dt.datetime.now(dt.timezone.utc).isoformat()
    records = [candidate_to_record(candidate, generated_at) for candidate in dedupe(all_candidates)]
    write_outputs(records, pages, out_dir)

    print(f"wrote {len(records)} records to {out_dir / 'term_dictionary.json'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
