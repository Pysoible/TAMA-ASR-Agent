# 说话人大模型领域词库

本项目用于建立面向 ASR 的领域词库，当前覆盖：

- 政府机构
- 公务员与机关办公
- 房地产
- 制造业
- 内容制作行业

词库主要用于两个方向：

1. 术语词库 -> LLM 扩句 -> TTS 合成 -> ASR 训练数据增强。
2. 术语词库 -> 热词/RAG/后处理纠错 -> ASR 推理阶段识别增强。

## 主要文件

```text
term_dictionary.json
```

根目录下的主词库文件，内容与 `lexicon/term_dictionary.json` 相同。

```text
lexicon/term_dictionary.json
```

脚本生成的完整词库 JSON。

```text
lexicon/crawl_report.json
```

采集报告，包含来源页面、领域统计和生成时间。

```text
scripts/crawl_lexicon.py
```

词库采集与合并脚本。

```text
config/lexicon_sources.json
```

公开网页采集来源配置。

```text
config/lexicon_seed_terms.json
```

领域种子词配置，用于补充常见口语词、简称、业务材料名和高价值 ASR 词。

```text
config/lexicon_patterns.json
```

规则扩展配置，用于按模板生成常见业务短语，例如“网签备案查询”“工单报工”“行政许可办理”。

## 词库规模

当前 `term_dictionary.json` 包含 12025 个词条：

```text
公务员与机关办公：4667
房地产：2443
制造业：2420
内容制作行业：1479
政府机构：1016
```

## JSON 结构

顶层结构：

```json
{
  "metadata": {},
  "sources": [],
  "terms": []
}
```

每个词条包含字段：

```json
{
  "term_id": "唯一 ID",
  "term": "标准词",
  "domain": "领域",
  "subdomain": "子领域",
  "term_type": "词条类型",
  "aliases": ["简称", "别名", "口语说法"],
  "pinyin": "拼音",
  "definition": "释义",
  "confusable_terms": [],
  "example_sentences": [],
  "priority": "high/medium/low",
  "asr_weight": 0.9,
  "source_name": "来源名称",
  "source_url": "来源链接",
  "review_status": "candidate"
}
```

## 重新生成词库

```bash
python3 scripts/crawl_lexicon.py \
  --config config/lexicon_sources.json \
  --seed-config config/lexicon_seed_terms.json \
  --pattern-config config/lexicon_patterns.json \
  --out-dir lexicon
```

重新生成后，如需同步根目录文件：

```bash
cp lexicon/term_dictionary.json term_dictionary.json
```

## 领域词 ASR 纠错 Pipeline

当前已加入一个 text-only ASR 领域词纠错 pipeline：

```text
ASR hyp/ref 数据 -> 抽取领域词错误样本 -> 领域词纠错索引 -> baseline 局部纠错 -> 指标评测
```

核心脚本：

```text
scripts/domain_term_correction_pipeline.py
```

### 1. 构建领域词纠错索引

```bash
python3 scripts/domain_term_correction_pipeline.py build-index \
  --lexicon high_frequency_confusable_terms.json \
  --output lexicon/domain_correction_index.json
```

输出：

```text
lexicon/domain_correction_index.json
```

索引包含：

- 标准领域词
- `confusable_terms -> 标准词` 映射
- 拼音索引
- domain/subdomain 信息

### 2. 从 ASR hyp/ref 数据抽取领域词错误样本

示例输入是 ChFT 风格 JSONL：

```json
{
  "key": "real_estate_274990",
  "ref": "正确文本",
  "hyp": "ASR错误文本",
  "utts": [
    {
      "utt_ref": "句级正确文本",
      "utt_hyp": "句级ASR错误文本"
    }
  ]
}
```

抽取命令：

```bash
python3 scripts/domain_term_correction_pipeline.py extract-errors \
  --input /Users/panyibo/Downloads/train.jsonl \
  --lexicon high_frequency_confusable_terms.json \
  --output data/domain_term_error_samples.jsonl \
  --report data/domain_term_error_report.json \
  --include-aliases
```

抽取条件：

```text
reference_text 中包含领域词
且 asr_text 中没有正确出现该领域词
```

输出：

```text
data/domain_term_error_samples.jsonl
data/domain_term_error_report.json
```

### 3. 运行 baseline 领域词纠错评测

```bash
python3 scripts/domain_term_correction_pipeline.py evaluate \
  --input data/domain_term_error_samples.jsonl \
  --index lexicon/domain_correction_index.json \
  --output data/domain_correction_predictions.jsonl \
  --report data/domain_correction_eval.json
```

默认使用较保守的 `--min-score 0.88`，优先减少误改。

输出：

```text
data/domain_correction_predictions.jsonl
data/domain_correction_eval.json
```

主要评测指标：

- `target_recovered`：被恢复的目标领域词数量
- `term_recall_after`：领域词恢复率
- `avg_cer_before`：纠错前平均 CER
- `avg_cer_after`：纠错后平均 CER
- `avg_cer_delta`：平均 CER 改善幅度

## 下一步建议

当前所有词条默认是 `review_status: candidate`。进入 LLM 扩句和 TTS 合成前，建议先人工审核：

1. 删除噪声词和低价值泛化词。
2. 补充真实 ASR 错词、音近词、同音词。
3. 把高频、高错、业务关键词设置为 `priority: high`。
4. 对重点词补充 `confusable_terms` 和 `example_sentences`。
