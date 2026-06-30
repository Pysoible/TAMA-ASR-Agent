# 说话人大模型领域词库任务总结

更新时间：2026-06-01

## 1. 任务背景

当前项目目标是为 Qwen3-Omni 相关 ASR/说话人大模型能力建立领域词库。词库主要服务两类用途：

1. 通过“专业词汇 -> LLM 扩句 -> TTS 合成”生成训练语音数据，用于提升 ASR 对专业词汇、机构名称、业务短语的识别能力。
2. 通过外挂知识、热词干预、RAG、后处理纠错等方式，在推理阶段辅助 ASR 更准确地识别领域词。

初始重点领域包括政府机构、公务员、房地产、制造行业等，后续扩展到公共事业与政府机构、房产、建筑、路建、建材、制造行业、能源、资源与重工业、商贸与零售行业、金融行业。

## 2. 已完成工作

### 2.1 主词库建设

已生成主词库 JSON：

- `term_dictionary.json`
- `lexicon/term_dictionary.json`

当前主词库规模：

| 文件 | 词条数 | 说明 |
|---|---:|---|
| `term_dictionary.json` | 12025 | 根目录主词库 |
| `lexicon/term_dictionary.json` | 12025 | lexicon 目录副本 |

主词库包含字段包括：

- `term_id`
- `term`
- `domain`
- `subdomain`
- `term_type`
- `aliases`
- `pinyin`
- `definition`
- `confusable_terms`
- `example_sentences`
- `priority`
- `asr_weight`
- `source_name`
- `source_url`
- `source_title`
- `evidence`
- `extraction_method`
- `review_status`
- `generated_at`

### 2.2 词库采集与生成脚本

已建立词库生成脚本和配置：

| 文件 | 作用 |
|---|---|
| `scripts/crawl_lexicon.py` | 采集、合并、规则扩展并生成主词库 |
| `config/lexicon_sources.json` | 公开网页采集来源配置 |
| `config/lexicon_seed_terms.json` | 领域种子词配置 |
| `config/lexicon_patterns.json` | 规则模板扩展配置 |
| `lexicon/crawl_report.json` | 采集报告 |

这部分用于持续扩充词库，而不是一次性手写固定词表。

### 2.3 高频混淆词词库

已生成高频混淆词 JSON：

- `high_frequency_confusable_terms.json`
- `lexicon/high_frequency_confusable_terms.json`

当前规模：2493 条。

各领域数量：

| Domain | 数量 |
|---|---:|
| 制造行业 | 364 |
| 公共事业与政府机构 | 330 |
| 房产 | 299 |
| 金融行业 | 262 |
| 能源 | 237 |
| 路建 | 218 |
| 建筑 | 201 |
| 建材 | 196 |
| 资源与重工业 | 194 |
| 商贸与零售行业 | 192 |

生成原则：

- 只给高频、短词、中短业务词生成 `confusable_terms`。
- 避免给很长、很偏、低频的词生成混淆项。
- 例如“自然资源管理”可以有类似“孜然资源管理”“自燃资源管理”“自然资源惯例”的混淆项。
- 类似“高新区退役军人服务站窗口”这类过长、过细的词不作为混淆词生成重点。

相关脚本：

- `scripts/generate_high_frequency_confusables.py`

### 2.4 Domain/Subdomain 二级分层

已生成二级领域分类 CSV：

- `domain_subdomain_taxonomy.csv`
- `domain_subdomain_taxonomy.md`

后续根据你的反馈，又增加了更严谨的联合国 ISIC 对齐版本：

- `isic_aligned_domain_subdomain_taxonomy.csv`

该文件保持两层结构：

```text
Domain -> Subdomain
```

同时补充了 ISIC 对齐字段：

- `isic_revision`
- `isic_sections`
- `isic_divisions`
- `isic_basis`

当前 ISIC 对齐表规模：87 个 subdomain。

| Domain | Subdomain 数量 |
|---|---:|
| 公共事业与政府机构 | 13 |
| 制造行业 | 11 |
| 资源与重工业 | 9 |
| 金融行业 | 9 |
| 房产 | 8 |
| 建筑 | 8 |
| 能源 | 8 |
| 路建 | 7 |
| 建材 | 7 |
| 商贸与零售行业 | 7 |

采用口径：

- 参考联合国统计司 ISIC 分类。
- 当前文件标注为 `ISIC Rev.5 (UNSD, 2024)`。
- 不直接照搬所有 ISIC class，而是用 ISIC 的 section/division 作为权威锚点，再映射成适合 ASR 词库使用的中文业务二级领域。

参考：

- https://unstats.un.org/unsd/classifications/Econ/isic
- https://unstats.un.org/unsd/classifications/Family/Detail/2095

## 3. review_status 字段含义

`review_status` 表示词条当前的审核状态。

当前主要值为：

| 值 | 含义 |
|---|---|
| `candidate` | 候选词条，由脚本、种子词、规则或采集流程生成，尚未人工审核 |

建议后续扩展为：

| 值 | 含义 |
|---|---|
| `candidate` | 候选，待审核 |
| `approved` | 已确认可用于 ASR/TTS/RAG |
| `rejected` | 不建议使用 |
| `needs_review` | 需要人工复核 |
| `deprecated` | 已废弃或被更合适词条替代 |

## 4. 当前重要边界

目前已经完成：

- 主词库 JSON 生成。
- 高频混淆词 JSON 生成。
- 领域二级分类表生成。
- ISIC 对齐版 Domain/Subdomain 表生成。
- 词库生成脚本和配置文件搭建。

目前尚未完成：

- `term_dictionary.json` 里的所有词条还没有完全重映射到新的 10 个 Domain 和 87 个 ISIC-aligned Subdomain。
- 主词库里仍有早期领域名，例如“政府机构”“公务员与机关办公”“房地产”“制造业”“内容制作行业”。
- `isic_aligned_domain_subdomain_taxonomy.csv` 当前是分类标准表，还没有完全反写到主词库每一条词。
- `confusable_terms` 当前是候选混淆项，仍需要抽样人工审核。
- 词条质量目前以自动生成和规则扩展为主，后续需要建立人工验收和版本管理流程。

## 5. GitHub 状态

之前已创建过 GitHub draft PR：

- 仓库：`Pysoible/Domainlexicon`
- 分支：`codex/update-domain-lexicon`
- PR：https://github.com/Pysoible/Domainlexicon/pull/1

需要注意：

- 当前本地目录 `/Users/panyibo/Documents/说话人大模型` 的 `main` 分支还没有本地提交记录。
- 当前最新生成的 `isic_aligned_domain_subdomain_taxonomy.csv` 仍在本地，尚未确认已推送到 GitHub。

## 6. 建议下一步

建议按以下顺序继续：

1. 以 `isic_aligned_domain_subdomain_taxonomy.csv` 作为新的标准分类表。
2. 写一个映射脚本，把 `term_dictionary.json` 中旧的 domain/subdomain 批量映射到新二级分类。
3. 重新生成新版主词库，例如 `term_dictionary.isic_aligned.json`。
4. 对高频词和混淆词做抽样审核，将可靠词条从 `candidate` 改成 `approved`。
5. 增加词库版本号，例如 `lexicon_version: 0.2.0`。
6. 再将本地最新文件提交并推送到 GitHub。

## 7. 当前核心产物清单

| 文件 | 状态 | 说明 |
|---|---|---|
| `term_dictionary.json` | 已生成 | 主词库，12025 条 |
| `lexicon/term_dictionary.json` | 已生成 | 主词库副本 |
| `high_frequency_confusable_terms.json` | 已生成 | 高频混淆词，2493 条 |
| `lexicon/high_frequency_confusable_terms.json` | 已生成 | 高频混淆词副本 |
| `isic_aligned_domain_subdomain_taxonomy.csv` | 已生成 | ISIC 对齐二级分类，87 个 subdomain |
| `domain_subdomain_taxonomy.csv` | 已生成 | 早期二级分类表 |
| `domain_subdomain_taxonomy.md` | 已生成 | 早期分类说明 |
| `scripts/crawl_lexicon.py` | 已生成 | 主词库采集与生成脚本 |
| `scripts/generate_high_frequency_confusables.py` | 已生成 | 高频混淆词生成脚本 |
| `config/lexicon_sources.json` | 已生成 | 采集来源配置 |
| `config/lexicon_seed_terms.json` | 已生成 | 种子词配置 |
| `config/lexicon_patterns.json` | 已生成 | 规则扩展模板 |
| `README.md` | 已生成 | 项目说明 |

