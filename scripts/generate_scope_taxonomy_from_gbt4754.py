#!/usr/bin/env python3
"""Generate scope-oriented taxonomy from GB/T 4754-2017.

This script intentionally does not map old business subdomains row-by-row.
It generates a fresh two-level taxonomy:

    Domain    = the business scope requested by the user
    subdomain = a GB/T 4754-2017 industry category name, without code prefix

GB/T codes are kept internally for traceability. The exported taxonomy keeps
only the user-facing two columns requested by the project: domain/subdomain.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import shutil
from collections import Counter
from pathlib import Path
from typing import Any


STANDARD = "GB/T 4754-2017 国民经济行业分类"


CLASSES: dict[str, dict[str, str]] = {
    "06": {"section_code": "B", "section_name": "采矿业", "division_code": "06", "division_name": "煤炭开采和洗选业"},
    "07": {"section_code": "B", "section_name": "采矿业", "division_code": "07", "division_name": "石油和天然气开采业"},
    "08": {"section_code": "B", "section_name": "采矿业", "division_code": "08", "division_name": "黑色金属矿采选业"},
    "09": {"section_code": "B", "section_name": "采矿业", "division_code": "09", "division_name": "有色金属矿采选业"},
    "10": {"section_code": "B", "section_name": "采矿业", "division_code": "10", "division_name": "非金属矿采选业"},
    "11": {"section_code": "B", "section_name": "采矿业", "division_code": "11", "division_name": "开采专业及辅助性活动"},
    "13": {"section_code": "C", "section_name": "制造业", "division_code": "13", "division_name": "农副食品加工业"},
    "14": {"section_code": "C", "section_name": "制造业", "division_code": "14", "division_name": "食品制造业"},
    "15": {"section_code": "C", "section_name": "制造业", "division_code": "15", "division_name": "酒、饮料和精制茶制造业"},
    "16": {"section_code": "C", "section_name": "制造业", "division_code": "16", "division_name": "烟草制品业"},
    "17": {"section_code": "C", "section_name": "制造业", "division_code": "17", "division_name": "纺织业"},
    "18": {"section_code": "C", "section_name": "制造业", "division_code": "18", "division_name": "纺织服装、服饰业"},
    "19": {"section_code": "C", "section_name": "制造业", "division_code": "19", "division_name": "皮革、毛皮、羽毛及其制品和制鞋业"},
    "20": {"section_code": "C", "section_name": "制造业", "division_code": "20", "division_name": "木材加工和木、竹、藤、棕、草制品业"},
    "21": {"section_code": "C", "section_name": "制造业", "division_code": "21", "division_name": "家具制造业"},
    "22": {"section_code": "C", "section_name": "制造业", "division_code": "22", "division_name": "造纸和纸制品业"},
    "23": {"section_code": "C", "section_name": "制造业", "division_code": "23", "division_name": "印刷和记录媒介复制业"},
    "24": {"section_code": "C", "section_name": "制造业", "division_code": "24", "division_name": "文教、工美、体育和娱乐用品制造业"},
    "25": {"section_code": "C", "section_name": "制造业", "division_code": "25", "division_name": "石油、煤炭及其他燃料加工业"},
    "26": {"section_code": "C", "section_name": "制造业", "division_code": "26", "division_name": "化学原料和化学制品制造业"},
    "27": {"section_code": "C", "section_name": "制造业", "division_code": "27", "division_name": "医药制造业"},
    "28": {"section_code": "C", "section_name": "制造业", "division_code": "28", "division_name": "化学纤维制造业"},
    "29": {"section_code": "C", "section_name": "制造业", "division_code": "29", "division_name": "橡胶和塑料制品业"},
    "30": {"section_code": "C", "section_name": "制造业", "division_code": "30", "division_name": "非金属矿物制品业"},
    "31": {"section_code": "C", "section_name": "制造业", "division_code": "31", "division_name": "黑色金属冶炼和压延加工业"},
    "32": {"section_code": "C", "section_name": "制造业", "division_code": "32", "division_name": "有色金属冶炼和压延加工业"},
    "33": {"section_code": "C", "section_name": "制造业", "division_code": "33", "division_name": "金属制品业"},
    "34": {"section_code": "C", "section_name": "制造业", "division_code": "34", "division_name": "通用设备制造业"},
    "35": {"section_code": "C", "section_name": "制造业", "division_code": "35", "division_name": "专用设备制造业"},
    "36": {"section_code": "C", "section_name": "制造业", "division_code": "36", "division_name": "汽车制造业"},
    "37": {"section_code": "C", "section_name": "制造业", "division_code": "37", "division_name": "铁路、船舶、航空航天和其他运输设备制造业"},
    "38": {"section_code": "C", "section_name": "制造业", "division_code": "38", "division_name": "电气机械和器材制造业"},
    "39": {"section_code": "C", "section_name": "制造业", "division_code": "39", "division_name": "计算机、通信和其他电子设备制造业"},
    "40": {"section_code": "C", "section_name": "制造业", "division_code": "40", "division_name": "仪器仪表制造业"},
    "41": {"section_code": "C", "section_name": "制造业", "division_code": "41", "division_name": "其他制造业"},
    "42": {"section_code": "C", "section_name": "制造业", "division_code": "42", "division_name": "废弃资源综合利用业"},
    "43": {"section_code": "C", "section_name": "制造业", "division_code": "43", "division_name": "金属制品、机械和设备修理业"},
    "44": {"section_code": "D", "section_name": "电力、热力、燃气及水生产和供应业", "division_code": "44", "division_name": "电力、热力生产和供应业"},
    "45": {"section_code": "D", "section_name": "电力、热力、燃气及水生产和供应业", "division_code": "45", "division_name": "燃气生产和供应业"},
    "46": {"section_code": "D", "section_name": "电力、热力、燃气及水生产和供应业", "division_code": "46", "division_name": "水的生产和供应业"},
    "47": {"section_code": "E", "section_name": "建筑业", "division_code": "47", "division_name": "房屋建筑业"},
    "48": {"section_code": "E", "section_name": "建筑业", "division_code": "48", "division_name": "土木工程建筑业"},
    "49": {"section_code": "E", "section_name": "建筑业", "division_code": "49", "division_name": "建筑安装业"},
    "50": {"section_code": "E", "section_name": "建筑业", "division_code": "50", "division_name": "建筑装饰、装修和其他建筑业"},
    "51": {"section_code": "F", "section_name": "批发和零售业", "division_code": "51", "division_name": "批发业"},
    "52": {"section_code": "F", "section_name": "批发和零售业", "division_code": "52", "division_name": "零售业"},
    "54": {"section_code": "G", "section_name": "交通运输、仓储和邮政业", "division_code": "54", "division_name": "道路运输业"},
    "59": {"section_code": "G", "section_name": "交通运输、仓储和邮政业", "division_code": "59", "division_name": "装卸搬运和仓储业"},
    "64": {"section_code": "I", "section_name": "信息传输、软件和信息技术服务业", "division_code": "64", "division_name": "互联网和相关服务"},
    "65": {"section_code": "I", "section_name": "信息传输、软件和信息技术服务业", "division_code": "65", "division_name": "软件和信息技术服务业"},
    "66": {"section_code": "J", "section_name": "金融业", "division_code": "66", "division_name": "货币金融服务"},
    "67": {"section_code": "J", "section_name": "金融业", "division_code": "67", "division_name": "资本市场服务"},
    "68": {"section_code": "J", "section_name": "金融业", "division_code": "68", "division_name": "保险业"},
    "69": {"section_code": "J", "section_name": "金融业", "division_code": "69", "division_name": "其他金融业"},
    "70": {"section_code": "K", "section_name": "房地产业", "division_code": "70", "division_name": "房地产业"},
    "71": {"section_code": "L", "section_name": "租赁和商务服务业", "division_code": "71", "division_name": "租赁业"},
    "72": {"section_code": "L", "section_name": "租赁和商务服务业", "division_code": "72", "division_name": "商务服务业"},
    "74": {"section_code": "M", "section_name": "科学研究和技术服务业", "division_code": "74", "division_name": "专业技术服务业"},
    "76": {"section_code": "N", "section_name": "水利、环境和公共设施管理业", "division_code": "76", "division_name": "水利管理业"},
    "77": {"section_code": "N", "section_name": "水利、环境和公共设施管理业", "division_code": "77", "division_name": "生态保护和环境治理业"},
    "78": {"section_code": "N", "section_name": "水利、环境和公共设施管理业", "division_code": "78", "division_name": "公共设施管理业"},
    "79": {"section_code": "N", "section_name": "水利、环境和公共设施管理业", "division_code": "79", "division_name": "土地管理业"},
    "83": {"section_code": "P", "section_name": "教育", "division_code": "83", "division_name": "教育"},
    "84": {"section_code": "Q", "section_name": "卫生和社会工作", "division_code": "84", "division_name": "卫生"},
    "85": {"section_code": "Q", "section_name": "卫生和社会工作", "division_code": "85", "division_name": "社会工作"},
    "91": {"section_code": "S", "section_name": "公共管理、社会保障和社会组织", "division_code": "91", "division_name": "中国共产党机关"},
    "92": {"section_code": "S", "section_name": "公共管理、社会保障和社会组织", "division_code": "92", "division_name": "国家机构"},
    "93": {"section_code": "S", "section_name": "公共管理、社会保障和社会组织", "division_code": "93", "division_name": "人民政协、民主党派"},
    "94": {"section_code": "S", "section_name": "公共管理、社会保障和社会组织", "division_code": "94", "division_name": "社会保障"},
    "95": {"section_code": "S", "section_name": "公共管理、社会保障和社会组织", "division_code": "95", "division_name": "群众团体、社会团体和其他成员组织"},
    "96": {"section_code": "S", "section_name": "公共管理、社会保障和社会组织", "division_code": "96", "division_name": "基层群众自治组织"},
    "701": {"section_code": "K", "section_name": "房地产业", "division_code": "70", "division_name": "房地产业", "group_code": "701", "group_name": "房地产开发经营"},
    "702": {"section_code": "K", "section_name": "房地产业", "division_code": "70", "division_name": "房地产业", "group_code": "702", "group_name": "物业管理"},
    "703": {"section_code": "K", "section_name": "房地产业", "division_code": "70", "division_name": "房地产业", "group_code": "703", "group_name": "房地产中介服务"},
    "704": {"section_code": "K", "section_name": "房地产业", "division_code": "70", "division_name": "房地产业", "group_code": "704", "group_name": "房地产租赁经营"},
    "709": {"section_code": "K", "section_name": "房地产业", "division_code": "70", "division_name": "房地产业", "group_code": "709", "group_name": "其他房地产业"},
}


SCOPE_TAXONOMY: dict[str, list[str]] = {
    "公共事业与政府机构": ["91", "92", "93", "94", "95", "96", "83", "84", "85", "44", "45", "46", "76", "77", "78", "79"],
    "房产": ["701", "702", "703", "704", "709", "79"],
    "建筑": ["47", "49", "50", "74"],
    "路建": ["48", "78", "74"],
    "建材": ["26", "29", "30", "31", "32", "33", "38", "74"],
    "制造行业": [f"{code:02d}" for code in range(13, 44)],
    "能源": ["06", "07", "25", "44", "45", "74"],
    "资源与重工业": ["06", "07", "08", "09", "10", "11", "25", "26", "30", "31", "32", "42", "77"],
    "商贸与零售行业": ["51", "52"],
    "金融行业": ["66", "67", "68", "69"],
}


LEGACY_PAIR_TO_CODE: dict[tuple[str, str], str] = {
    ("公共事业与政府机构", "政府机构与部门"): "92",
    ("公共事业与政府机构", "基层治理组织"): "96",
    ("公共事业与政府机构", "政务服务大厅与窗口"): "92",
    ("公共事业与政府机构", "行政审批与许可"): "92",
    ("公共事业与政府机构", "公共服务与证明"): "92",
    ("公共事业与政府机构", "社保医保与民生保障"): "94",
    ("公共事业与政府机构", "热线信访与工单"): "92",
    ("公共事业与政府机构", "燃气供热与市政管线"): "45",
    ("房产", "商品房销售交易"): "701",
    ("房产", "不动产登记与产权"): "79",
    ("房产", "抵押解押与过户"): "79",
    ("房产", "住房金融与公积金"): "709",
    ("房产", "税费票据"): "709",
    ("房产", "规划面积指标"): "701",
    ("房产", "交付验收与物业"): "702",
    ("建筑", "设计勘察与图纸"): "74",
    ("建筑", "施工进度与现场管理"): "47",
    ("建筑", "质量验收与安全隐患"): "47",
    ("建筑", "造价合同与结算"): "74",
    ("建筑", "材料设备与报验"): "49",
    ("建筑", "竣工验收与资料移交"): "47",
    ("建筑", "BIM 与智慧工地"): "74",
    ("路建", "市政道路与公路工程"): "48",
    ("路建", "桥梁工程"): "48",
    ("路建", "隧道工程"): "48",
    ("路建", "路基工程"): "48",
    ("路建", "路面工程"): "48",
    ("路建", "交通安全设施"): "48",
    ("路建", "道路养护与病害处置"): "78",
    ("路建", "测量试验与检测"): "74",
    ("建材", "水泥混凝土"): "30",
    ("建材", "砂石骨料"): "30",
    ("建材", "钢材金属"): "31",
    ("建材", "防水保温"): "30",
    ("建材", "装饰装修材料"): "30",
    ("建材", "管材线缆"): "29",
    ("建材", "检测认证与报验"): "74",
    ("制造行业", "生产计划与工单"): "34",
    ("制造行业", "工艺工序与标准作业"): "34",
    ("制造行业", "质量检验与追溯"): "34",
    ("制造行业", "不良返工与客诉"): "34",
    ("制造行业", "设备点检与 OEE"): "43",
    ("制造行业", "物料库存与仓储"): "34",
    ("制造行业", "工业系统与数据平台"): "39",
    ("制造行业", "精益现场管理"): "34",
    ("制造行业", "加工制造工艺"): "34",
    ("制造行业", "供应链协同"): "34",
    ("能源", "发电业务"): "44",
    ("能源", "输配电与电网调度"): "44",
    ("能源", "新能源"): "44",
    ("能源", "储能"): "44",
    ("能源", "油气与管网"): "45",
    ("能源", "煤炭"): "06",
    ("能源", "充换电与氢能"): "44",
    ("能源", "能源市场交易"): "44",
    ("能源", "能耗与碳管理"): "74",
    ("资源与重工业", "矿产资源"): "11",
    ("资源与重工业", "钢铁冶金"): "31",
    ("资源与重工业", "有色金属"): "32",
    ("资源与重工业", "基础化工与精细化工"): "26",
    ("资源与重工业", "石化炼化"): "25",
    ("资源与重工业", "环保固废"): "77",
    ("资源与重工业", "安全生产"): "11",
    ("商贸与零售行业", "商品管理"): "52",
    ("商贸与零售行业", "门店运营"): "52",
    ("商贸与零售行业", "采购供应"): "51",
    ("商贸与零售行业", "仓配物流"): "51",
    ("商贸与零售行业", "电商运营"): "52",
    ("商贸与零售行业", "会员营销"): "52",
    ("商贸与零售行业", "客服售后"): "52",
    ("商贸与零售行业", "合规监管"): "52",
    ("金融行业", "银行账户与存贷款"): "66",
    ("金融行业", "支付清算"): "66",
    ("金融行业", "信贷风控"): "66",
    ("金融行业", "保险业务"): "68",
    ("金融行业", "证券基金"): "67",
    ("金融行业", "期货衍生品"): "67",
    ("金融行业", "财富资管"): "67",
    ("金融行业", "金融科技"): "69",
    ("金融行业", "合规监管"): "69",
    ("金融行业", "公司金融"): "66",
}


def label_for(code: str) -> str:
    item = CLASSES[code]
    return item.get("group_name") or item["division_name"]


def row_for(domain: str, code: str) -> dict[str, str]:
    item = CLASSES[code]
    return {
        "domain": domain,
        "subdomain": label_for(code),
        "hierarchy_path": f"{domain} > {label_for(code)}",
        "gbt4754_level": "中类" if "group_code" in item else "大类",
        "gbt4754_code": item.get("group_code") or item["division_code"],
        "section_code": item["section_code"],
        "section_name": item["section_name"],
        "division_code": item["division_code"],
        "division_name": item["division_name"],
        "group_code": item.get("group_code", ""),
        "group_name": item.get("group_name", ""),
        "classification_standard": STANDARD,
    }


def backup_once(path: Path) -> None:
    if path.exists():
        backup = path.with_suffix(path.suffix + ".pre_scope_taxonomy.bak")
        if not backup.exists():
            shutil.copy2(path, backup)


def write_taxonomy(csv_paths: list[Path], json_paths: list[Path]) -> list[dict[str, Any]]:
    rows = [row_for(domain, code) for domain, codes in SCOPE_TAXONOMY.items() for code in codes]
    public_rows = [{"domain": row["domain"], "subdomain": row["subdomain"]} for row in rows]
    fieldnames = ["domain", "subdomain"]
    results: list[dict[str, Any]] = []
    for path in csv_paths:
        backup_once(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, quoting=csv.QUOTE_ALL)
            writer.writeheader()
            writer.writerows(public_rows)
        results.append({"path": str(path), "rows": len(rows), "type": "csv"})

    payload = {
        "taxonomies": public_rows,
    }
    for path in json_paths:
        backup_once(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        results.append({"path": str(path), "rows": len(rows), "type": "json"})
    return results


def code_for_term(term: dict[str, Any]) -> str:
    legacy_domain = term.get("legacy_domain") or term.get("domain", "")
    legacy_subdomain = term.get("legacy_subdomain") or term.get("subdomain", "")
    code = LEGACY_PAIR_TO_CODE.get((legacy_domain, legacy_subdomain))
    if code:
        return code
    division_code = str(term.get("industry_division_code", "")).zfill(2)
    group_code = str(term.get("gbt4754_code", ""))
    if group_code in CLASSES:
        return group_code
    if division_code in CLASSES:
        return division_code
    return "34"


def update_lexicon_json(paths: list[Path]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for path in paths:
        backup_once(path)
        payload = json.loads(path.read_text(encoding="utf-8"))
        terms = payload.get("terms", [])
        domain_counts: Counter[str] = Counter()
        subdomain_counts: Counter[str] = Counter()
        for term in terms:
            legacy_domain = term.get("legacy_domain") or term.get("domain", "")
            legacy_subdomain = term.get("legacy_subdomain") or term.get("subdomain", "")
            code = code_for_term(term)
            item = CLASSES[code]
            domain = legacy_domain
            subdomain = label_for(code)
            term["domain"] = domain
            term["subdomain"] = subdomain
            term["hierarchy_path"] = f"{domain} > {subdomain}"
            term["legacy_domain"] = legacy_domain
            term["legacy_subdomain"] = legacy_subdomain
            term["classification_standard"] = STANDARD
            term["gbt4754_level"] = "中类" if "group_code" in item else "大类"
            term["gbt4754_code"] = item.get("group_code") or item["division_code"]
            term["section_code"] = item["section_code"]
            term["section_name"] = item["section_name"]
            term["division_code"] = item["division_code"]
            term["division_name"] = item["division_name"]
            if "group_code" in item:
                term["group_code"] = item["group_code"]
                term["group_name"] = item["group_name"]
            else:
                term.pop("group_code", None)
                term.pop("group_name", None)
            domain_counts[domain] += 1
            subdomain_counts[f"{domain} > {subdomain}"] += 1

        metadata = payload.setdefault("metadata", {})
        metadata["classification_standard"] = STANDARD
        metadata["classification_level"] = "domain=业务范围, subdomain=GB/T 4754 类目名称"
        metadata["aligned_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        metadata["domain_counts"] = dict(domain_counts.most_common())
        metadata["subdomain_counts"] = dict(subdomain_counts.most_common())
        metadata["term_count"] = len(terms)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        results.append({"path": str(path), "terms": len(terms), "domain_counts": dict(domain_counts.most_common())})
    return results


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", action="append", type=Path, default=[])
    parser.add_argument("--taxonomy-json", action="append", type=Path, default=[])
    parser.add_argument("--lexicon-json", action="append", type=Path, default=[])
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    result = {
        "taxonomy": write_taxonomy(args.csv, args.taxonomy_json),
        "lexicon_json": update_lexicon_json(args.lexicon_json),
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
