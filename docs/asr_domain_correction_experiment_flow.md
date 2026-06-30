# ASR 领域词纠错实验流程

这份文档讲清楚一件事：

> 先用 Qwen3-Omni 跑出 `asr_text`，再发现领域词识别错误，最后用领域词库做保守纠错。

## 1. 一张图看懂流程

```mermaid
flowchart LR
  A["音频<br/>数据集或业务录音"] --> B["Qwen3-Omni ASR"]
  B --> C["原始 asr_text"]
  C --> D["发现领域词错误"]
  D --> E["词库召回候选词"]
  E --> F["判断是否纠正"]
  F --> G["corrected_text"]
  G --> H["错误样本反哺词库"]
```

核心产物：

| 产物 | 文件 |
|---|---|
| ASR 输出 | `data/contextasr_bench_mandarin/qwen3_omni_asr_outputs.jsonl` |
| 领域词错误样本 | `data/contextasr_bench_mandarin/contextasr_domain_lexicon_error_samples.json` |
| 纠错索引 | `lexicon/domain_correction_index.json` |
| 纠错结果 | `data/domain_correction_predictions.jsonl` |

## 2. 离线实验和线上业务不一样

| 场景 | 有无 reference/entity | 作用 |
|---|---:|---|
| ContextASR 这类 benchmark | 有 | 用来发现错误、评估效果、造错误样本 |
| 真实业务音频 | 没有 | 只能根据词库、上下文和 domain/subdomain 做保守纠错 |

所以：

```text
离线：reference/entity + asr_text -> 判断 ASR 错在哪里
线上：asr_text + 词库/RAG -> 判断要不要改
```

## 3. 贯穿例子

输入音频在 benchmark 里的标准信息：

```json
{
  "uniq_id": "NLPCC2018_TASK4-001476_ZH",
  "reference_text": "我取个三相异步电动机的检测报告",
  "entity_list": ["三相异步电动机"],
  "audio_url": "https://huggingface.co/.../NLPCC2018_TASK4-001476_ZH.wav"
}
```

Qwen3-Omni 跑出来：

```json
{
  "uniq_id": "NLPCC2018_TASK4-001476_ZH",
  "asr_text": "我取个三相异步电动机的检测抱告"
}
```

领域词库中有：

```json
{
  "term": "检测报告",
  "domain": "建材",
  "subdomain": "专业技术服务业",
  "confusable_terms": ["检测抱告", "见测报告"]
}
```

因此可以得到错误样本：

```json
{
  "target_term": "检测报告",
  "wrong_span": "检测抱告",
  "lexicon_domain": "建材",
  "lexicon_subdomain": "专业技术服务业",
  "error_type": "domain_lexicon_term_missing_or_corrupted"
}
```

最后纠错输出：

```json
{
  "asr_text": "我取个三相异步电动机的检测抱告",
  "corrected_text": "我取个三相异步电动机的检测报告",
  "corrections": [
    {
      "wrong": "检测抱告",
      "correct": "检测报告",
      "score": 0.96,
      "reason": "known_confusable"
    }
  ]
}
```

## 4. 每一步具体做什么

| 步骤 | 输入 | 做什么 | 输出 |
|---|---|---|---|
| 1. ASR | 音频 | 用 Qwen3-Omni 转写 | `asr_text` |
| 2. 错误发现 | `reference_text/entity_list/asr_text` | 判断领域词是否缺失或错识别 | `target_term/wrong_span` |
| 3. 候选召回 | `wrong_span + 词库` | 找可能的正确词 | 候选词列表 |
| 4. 纠错判断 | 候选词、拼音、上下文、domain | 判断是否要改 | `correct/no_change` |
| 5. 反哺词库 | 已确认错误样本 | 增加高频混淆词 | `confusable_terms` |

## 5. 怎么判断要不要改

```mermaid
flowchart TD
  A["疑似 wrong_span"] --> B{"词库有候选吗？"}
  B -- 否 --> N["no_change"]
  B -- 是 --> C{"音近/拼音接近吗？"}
  C -- 否 --> N
  C -- 是 --> D{"domain/subdomain 支持吗？"}
  D -- 否 --> N
  D -- 是 --> E{"上下文支持吗？"}
  E -- 否 --> N
  E -- 是 --> F{"span 边界准确吗？"}
  F -- 否 --> R["人工 review"]
  F -- 是 --> G["纠正"]
```

判断原则：

| 规则 | 例子 |
|---|---|
| 已知混淆词优先 | `检测抱告 -> 检测报告` |
| 拼音音近可以召回 | `线房 -> 现房` |
| domain/subdomain 限制候选 | 房产场景优先召回 `现房/期房/预售证` |
| 上下文必须支持 | “管理部门、发布通知”支持 `自然资源` |
| 低置信不改 | 不确定就 `no_change` |



## 6. 错误样本如何反哺词库

确认过的高频错误可以写回词库：

```json
{
  "term": "检测报告",
  "domain": "建材",
  "subdomain": "专业技术服务业",
  "confusable_terms": ["检测抱告", "见测报告"],
  "review_status": "reviewed"
}
```

不建议写回的情况：

| 情况 | 原因 |
|---|---|
| 很长机构名或长句片段 | 容易过拟合 |
| wrong_span 边界不准 | 会污染词库 |
| 只出现一次的偏词 | 优先级低 |

## 7. 一句话总结

这个实验不是做一个“大词表”，而是做一个闭环：

```text
Qwen3-Omni asr_text
-> 发现领域词错误
-> 词库召回候选
-> 保守纠错
-> 评估效果
-> 反哺词库
```

