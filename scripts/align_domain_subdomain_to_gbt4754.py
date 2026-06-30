#!/usr/bin/env python3
"""Align lexicon domain/subdomain labels to GB/T 4754-2017.

The source standard is `GB/T 4754-2017 国民经济行业分类`, whose hierarchy is:

    门类 -> 大类 -> 中类 -> 小类

This project keeps a two-level taxonomy for ASR/RAG, so the alignment uses:

    domain    = 门类代码 + 门类名称
    subdomain = 大类代码 + 大类名称
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import shutil
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any


STANDARD_NAME = "GB/T 4754-2017 国民经济行业分类"


@dataclass(frozen=True)
class IndustryClass:
    section_code: str
    section_name: str
    division_code: str
    division_name: str

    @property
    def domain(self) -> str:
        return f"{self.section_code} {self.section_name}"

    @property
    def subdomain(self) -> str:
        return f"{self.division_code} {self.division_name}"

    @property
    def hierarchy_path(self) -> str:
        return f"{self.domain} > {self.subdomain}"


INDUSTRIES: dict[str, IndustryClass] = {
    "B06": IndustryClass("B", "采矿业", "06", "煤炭开采和洗选业"),
    "B07": IndustryClass("B", "采矿业", "07", "石油和天然气开采业"),
    "B08": IndustryClass("B", "采矿业", "08", "黑色金属矿采选业"),
    "B09": IndustryClass("B", "采矿业", "09", "有色金属矿采选业"),
    "B10": IndustryClass("B", "采矿业", "10", "非金属矿采选业"),
    "B11": IndustryClass("B", "采矿业", "11", "开采专业及辅助性活动"),
    "C25": IndustryClass("C", "制造业", "25", "石油、煤炭及其他燃料加工业"),
    "C26": IndustryClass("C", "制造业", "26", "化学原料和化学制品制造业"),
    "C29": IndustryClass("C", "制造业", "29", "橡胶和塑料制品业"),
    "C30": IndustryClass("C", "制造业", "30", "非金属矿物制品业"),
    "C31": IndustryClass("C", "制造业", "31", "黑色金属冶炼和压延加工业"),
    "C32": IndustryClass("C", "制造业", "32", "有色金属冶炼和压延加工业"),
    "C33": IndustryClass("C", "制造业", "33", "金属制品业"),
    "C34": IndustryClass("C", "制造业", "34", "通用设备制造业"),
    "C35": IndustryClass("C", "制造业", "35", "专用设备制造业"),
    "C38": IndustryClass("C", "制造业", "38", "电气机械和器材制造业"),
    "C41": IndustryClass("C", "制造业", "41", "其他制造业"),
    "C42": IndustryClass("C", "制造业", "42", "废弃资源综合利用业"),
    "C43": IndustryClass("C", "制造业", "43", "金属制品、机械和设备修理业"),
    "D44": IndustryClass("D", "电力、热力、燃气及水生产和供应业", "44", "电力、热力生产和供应业"),
    "D45": IndustryClass("D", "电力、热力、燃气及水生产和供应业", "45", "燃气生产和供应业"),
    "D46": IndustryClass("D", "电力、热力、燃气及水生产和供应业", "46", "水的生产和供应业"),
    "E47": IndustryClass("E", "建筑业", "47", "房屋建筑业"),
    "E48": IndustryClass("E", "建筑业", "48", "土木工程建筑业"),
    "E49": IndustryClass("E", "建筑业", "49", "建筑安装业"),
    "E50": IndustryClass("E", "建筑业", "50", "建筑装饰、装修和其他建筑业"),
    "F51": IndustryClass("F", "批发和零售业", "51", "批发业"),
    "F52": IndustryClass("F", "批发和零售业", "52", "零售业"),
    "G54": IndustryClass("G", "交通运输、仓储和邮政业", "54", "道路运输业"),
    "G59": IndustryClass("G", "交通运输、仓储和邮政业", "59", "装卸搬运和仓储业"),
    "I64": IndustryClass("I", "信息传输、软件和信息技术服务业", "64", "互联网和相关服务"),
    "I65": IndustryClass("I", "信息传输、软件和信息技术服务业", "65", "软件和信息技术服务业"),
    "J66": IndustryClass("J", "金融业", "66", "货币金融服务"),
    "J67": IndustryClass("J", "金融业", "67", "资本市场服务"),
    "J68": IndustryClass("J", "金融业", "68", "保险业"),
    "J69": IndustryClass("J", "金融业", "69", "其他金融业"),
    "K70": IndustryClass("K", "房地产业", "70", "房地产业"),
    "L71": IndustryClass("L", "租赁和商务服务业", "71", "租赁业"),
    "L72": IndustryClass("L", "租赁和商务服务业", "72", "商务服务业"),
    "M74": IndustryClass("M", "科学研究和技术服务业", "74", "专业技术服务业"),
    "N77": IndustryClass("N", "水利、环境和公共设施管理业", "77", "生态保护和环境治理业"),
    "N78": IndustryClass("N", "水利、环境和公共设施管理业", "78", "公共设施管理业"),
    "N79": IndustryClass("N", "水利、环境和公共设施管理业", "79", "土地管理业"),
    "P83": IndustryClass("P", "教育", "83", "教育"),
    "Q84": IndustryClass("Q", "卫生和社会工作", "84", "卫生"),
    "S92": IndustryClass("S", "公共管理、社会保障和社会组织", "92", "国家机构"),
    "S94": IndustryClass("S", "公共管理、社会保障和社会组织", "94", "社会保障"),
    "S96": IndustryClass("S", "公共管理、社会保障和社会组织", "96", "基层群众自治组织"),
}


PAIR_TO_CODE: dict[tuple[str, str], str] = {
    ("公共事业与政府机构", "政府机构与部门"): "S92",
    ("公共事业与政府机构", "基层治理组织"): "S96",
    ("公共事业与政府机构", "政务服务大厅与窗口"): "S92",
    ("公共事业与政府机构", "行政审批与许可"): "S92",
    ("公共事业与政府机构", "公共服务与证明"): "S92",
    ("公共事业与政府机构", "社保医保与民生保障"): "S94",
    ("公共事业与政府机构", "教育医疗与公共卫生"): "Q84",
    ("公共事业与政府机构", "公共资源交易与政府采购"): "L72",
    ("公共事业与政府机构", "市场监管与综合执法"): "S92",
    ("公共事业与政府机构", "热线信访与工单"): "S92",
    ("公共事业与政府机构", "机关办公与公文会议"): "S92",
    ("公共事业与政府机构", "供水排水与污水处理"): "D46",
    ("公共事业与政府机构", "燃气供热与市政管线"): "D45",
    ("公共事业与政府机构", "环卫园林与市容管理"): "N78",
    ("公共事业与政府机构", "公共交通与停车服务"): "G54",
    ("公共事业与政府机构", "应急消防与安全监管"): "S92",
    ("房产", "开发建设与投资"): "K70",
    ("房产", "商品房销售交易"): "K70",
    ("房产", "二手房交易与经纪"): "K70",
    ("房产", "不动产登记与产权"): "N79",
    ("房产", "抵押解押与过户"): "K70",
    ("房产", "住房金融与公积金"): "J66",
    ("房产", "税费票据"): "S92",
    ("房产", "规划面积指标"): "K70",
    ("房产", "交付验收与物业"): "K70",
    ("房产", "住房政策与保障房"): "S92",
    ("建筑", "房建土建与安装工程"): "E47",
    ("建筑", "设计勘察与图纸"): "M74",
    ("建筑", "施工进度与现场管理"): "E47",
    ("建筑", "质量验收与安全隐患"): "E47",
    ("建筑", "造价合同与结算"): "M74",
    ("建筑", "材料设备与报验"): "E49",
    ("建筑", "竣工验收与资料移交"): "E47",
    ("建筑", "BIM 与智慧工地"): "I65",
    ("建筑", "劳务分包与实名制"): "E47",
    ("建筑", "工程监理与巡检"): "M74",
    ("建筑", "工程机械与临设"): "L71",
    ("路建", "市政道路与公路工程"): "E48",
    ("路建", "桥梁工程"): "E48",
    ("路建", "隧道工程"): "E48",
    ("路建", "路基工程"): "E48",
    ("路建", "路面工程"): "E48",
    ("路建", "交通安全设施"): "E48",
    ("路建", "道路养护与病害处置"): "E48",
    ("路建", "测量试验与检测"): "M74",
    ("路建", "交通组织与占道施工"): "E48",
    ("路建", "轨道交通建设"): "E48",
    ("建材", "水泥混凝土"): "C30",
    ("建材", "砂石骨料"): "C30",
    ("建材", "钢材金属"): "C31",
    ("建材", "砌体墙材"): "C30",
    ("建材", "防水保温"): "C30",
    ("建材", "玻璃陶瓷"): "C30",
    ("建材", "装饰装修材料"): "C30",
    ("建材", "管材线缆"): "C29",
    ("建材", "检测认证与报验"): "M74",
    ("制造行业", "生产计划与工单"): "C34",
    ("制造行业", "工艺工序与标准作业"): "C34",
    ("制造行业", "质量检验与追溯"): "C34",
    ("制造行业", "不良返工与客诉"): "C34",
    ("制造行业", "设备点检与 OEE"): "C43",
    ("制造行业", "物料库存与仓储"): "G59",
    ("制造行业", "工业系统与数据平台"): "I65",
    ("制造行业", "精益现场管理"): "C34",
    ("制造行业", "加工制造工艺"): "C34",
    ("制造行业", "供应链协同"): "L72",
    ("制造行业", "工业安全与环保"): "M74",
    ("制造行业", "工业统计与经营指标"): "C34",
    ("能源", "发电业务"): "D44",
    ("能源", "输配电与电网调度"): "D44",
    ("能源", "新能源"): "D44",
    ("能源", "储能"): "D44",
    ("能源", "油气与管网"): "D45",
    ("能源", "煤炭"): "B06",
    ("能源", "充换电与氢能"): "D44",
    ("能源", "能源市场交易"): "D44",
    ("能源", "能耗与碳管理"): "M74",
    ("能源", "安全运维与抢修"): "D44",
    ("资源与重工业", "矿产资源"): "B11",
    ("资源与重工业", "钢铁冶金"): "C31",
    ("资源与重工业", "有色金属"): "C32",
    ("资源与重工业", "基础化工与精细化工"): "C26",
    ("资源与重工业", "石化炼化"): "C25",
    ("资源与重工业", "建材重工"): "C30",
    ("资源与重工业", "装备重工"): "C35",
    ("资源与重工业", "环保固废"): "N77",
    ("资源与重工业", "安全生产"): "M74",
    ("资源与重工业", "资源交易"): "L72",
    ("商贸与零售行业", "商品管理"): "F52",
    ("商贸与零售行业", "门店运营"): "F52",
    ("商贸与零售行业", "采购供应"): "F51",
    ("商贸与零售行业", "仓配物流"): "G59",
    ("商贸与零售行业", "电商运营"): "I64",
    ("商贸与零售行业", "会员营销"): "F52",
    ("商贸与零售行业", "价格结算"): "F52",
    ("商贸与零售行业", "客服售后"): "F52",
    ("商贸与零售行业", "合规监管"): "F52",
    ("金融行业", "银行账户与存贷款"): "J66",
    ("金融行业", "支付清算"): "J66",
    ("金融行业", "信贷风控"): "J66",
    ("金融行业", "保险业务"): "J68",
    ("金融行业", "证券基金"): "J67",
    ("金融行业", "期货衍生品"): "J67",
    ("金融行业", "财富资管"): "J67",
    ("金融行业", "金融科技"): "J66",
    ("金融行业", "合规监管"): "S92",
    ("金融行业", "公司金融"): "J66",
    ("金融行业", "融资租赁与保理"): "J69",
}


def refine_code_for_term(default_code: str, term: str, old_domain: str, old_subdomain: str) -> str:
    text = term.lower()
    if old_subdomain == "燃气供热与市政管线":
        if any(key in term for key in ["供水", "排水", "污水", "二次供水"]):
            return "D46"
        if any(key in term for key in ["供热", "热力"]):
            return "D44"
        if "燃气" in term:
            return "D45"
    if old_subdomain == "管材线缆":
        if any(key in term for key in ["电缆", "线缆", "桥架"]):
            return "C38"
        if any(key in term for key in ["ppr", "pvc", "管"]):
            return "C29"
    if old_subdomain == "矿产资源":
        if "煤" in term:
            return "B06"
        if any(key in term for key in ["铁矿", "黑色金属"]):
            return "B08"
        if any(key in term for key in ["铜", "铝", "有色"]):
            return "B09"
        if any(key in term for key in ["非金属", "石灰石", "砂石"]):
            return "B10"
    if old_subdomain in {"金融科技", "工业系统与数据平台", "BIM 与智慧工地"}:
        if any(key in text for key in ["api", "mes", "erp", "bom", "plm", "wms", "scada", "bim"]):
            return "I65"
    return default_code


def resolve_industry(old_domain: str, old_subdomain: str, term: str = "") -> IndustryClass:
    code = PAIR_TO_CODE.get((old_domain, old_subdomain))
    if not code:
        raise KeyError(f"No GB/T 4754 mapping for {old_domain} > {old_subdomain}")
    code = refine_code_for_term(code, term, old_domain, old_subdomain)
    return INDUSTRIES[code]


def backup_once(path: Path) -> None:
    backup = path.with_suffix(path.suffix + ".pre_gbt4754.bak")
    if not backup.exists():
        shutil.copy2(path, backup)


def align_json(path: Path, source_pdf: str) -> dict[str, Any]:
    backup_once(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    terms = payload.get("terms", [])
    old_domain_counts = Counter(term.get("domain", "") for term in terms)
    new_domain_counts: Counter[str] = Counter()
    new_subdomain_counts: Counter[str] = Counter()

    for term in terms:
        legacy_domain = term.get("legacy_domain") or term.get("domain", "")
        legacy_subdomain = term.get("legacy_subdomain") or term.get("subdomain", "")
        industry = resolve_industry(legacy_domain, legacy_subdomain, term.get("term", ""))
        term["legacy_domain"] = legacy_domain
        term["legacy_subdomain"] = legacy_subdomain
        term["classification_standard"] = STANDARD_NAME
        term["industry_section_code"] = industry.section_code
        term["industry_division_code"] = industry.division_code
        term["domain"] = industry.domain
        term["subdomain"] = industry.subdomain
        term["hierarchy_path"] = industry.hierarchy_path
        new_domain_counts[industry.domain] += 1
        new_subdomain_counts[industry.hierarchy_path] += 1

    metadata = payload.setdefault("metadata", {})
    metadata["classification_standard"] = STANDARD_NAME
    metadata["classification_level"] = "domain=门类, subdomain=大类"
    metadata["classification_source_pdf"] = source_pdf
    metadata["aligned_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    metadata["legacy_domain_counts"] = dict(old_domain_counts.most_common())
    metadata["domain_counts"] = dict(new_domain_counts.most_common())
    metadata["subdomain_counts"] = dict(new_subdomain_counts.most_common())
    metadata["term_count"] = len(terms)

    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "path": str(path),
        "term_count": len(terms),
        "domain_counts": dict(new_domain_counts.most_common()),
        "subdomain_count": len(new_subdomain_counts),
    }


def align_csv(path: Path, source_pdf: str) -> dict[str, Any]:
    backup_once(path)
    with path.open(newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))

    new_domain_counts: Counter[str] = Counter()
    new_subdomain_counts: Counter[str] = Counter()
    for row in rows:
        legacy_domain = row.get("legacy_domain") or row.get("domain", "")
        legacy_subdomain = row.get("legacy_subdomain") or row.get("subdomain", "")
        industry = resolve_industry(legacy_domain, legacy_subdomain)
        row["legacy_domain"] = legacy_domain
        row["legacy_subdomain"] = legacy_subdomain
        row["classification_standard"] = STANDARD_NAME
        row["classification_source_pdf"] = source_pdf
        row["industry_section_code"] = industry.section_code
        row["industry_division_code"] = industry.division_code
        row["domain"] = industry.domain
        row["subdomain"] = industry.subdomain
        row["hierarchy_path"] = industry.hierarchy_path
        new_domain_counts[industry.domain] += 1
        new_subdomain_counts[industry.hierarchy_path] += 1

    preferred = [
        "domain",
        "subdomain",
        "hierarchy_path",
        "industry_section_code",
        "industry_division_code",
        "classification_standard",
        "classification_source_pdf",
        "legacy_domain",
        "legacy_subdomain",
    ]
    existing = list(rows[0].keys()) if rows else []
    fieldnames = preferred + [name for name in existing if name not in preferred]

    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, quoting=csv.QUOTE_ALL)
        writer.writeheader()
        writer.writerows(rows)

    return {
        "path": str(path),
        "row_count": len(rows),
        "domain_counts": dict(new_domain_counts.most_common()),
        "subdomain_count": len(new_subdomain_counts),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="append", type=Path, default=[])
    parser.add_argument("--csv", action="append", type=Path, default=[])
    parser.add_argument("--source-pdf", required=True)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    results: dict[str, list[dict[str, Any]]] = {"json": [], "csv": []}
    for json_path in args.json:
        results["json"].append(align_json(json_path, args.source_pdf))
    for csv_path in args.csv:
        results["csv"].append(align_csv(csv_path, args.source_pdf))
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
