# 动态领域词库部署与使用

## 1. 数据格式

每批 ASR 测试保存为 JSONL，每行包含：

```json
{
  "keyword": "容积率",
  "domain": "房产",
  "subdomain": "房地产开发经营",
  "reference_text": "项目采用较低的容积率。",
  "audio_path": "/data/audio/001.wav",
  "asr_text": "项目采用较低的融资率。"
}
```

新词如果已有权威证据，可额外提供：

```json
{
  "source_urls": ["https://www.gov.cn/example.html"],
  "source_evidence": "原文中包含该候选领域词的句子"
}
```

## 2. 本机或服务器部署

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

初始化现有 2493 条基础词：

```bash
python -m dynamic_lexicon.cli \
  --db runtime/dynamic_lexicon.db \
  init \
  --lexicon /path/to/high_frequency_confusable_terms.json
```

导入一批 ASR 结果：

```bash
python -m dynamic_lexicon.cli \
  --db runtime/dynamic_lexicon.db \
  ingest \
  --batch-id batch_20260611_001 \
  --input examples/asr_batch.jsonl
```

发布新版本：

```bash
python -m dynamic_lexicon.cli \
  --db runtime/dynamic_lexicon.db \
  --releases-dir runtime/releases \
  publish \
  --version 1.1.0
```

启动 HTTP 服务：

```bash
python -m dynamic_lexicon.cli \
  --db runtime/dynamic_lexicon.db \
  --releases-dir runtime/releases \
  serve --host 0.0.0.0 --port 8000
```

接口文档位于 `http://服务器地址:8000/docs`。

## 3. Docker 部署

```bash
docker compose -f deploy/docker-compose.yml up -d --build
```

首次启动后导入基础词库：

```bash
curl -X POST http://localhost:8000/admin/initialize \
  -H 'Content-Type: application/json' \
  -d '{"lexicon_path":"/app/lexicon/high_frequency_confusable_terms.json"}'
```

## 4. 接入 ASR

推理前获取当前热词：

```text
GET /artifacts/current/hotwords.json
```

识别后获取纠错索引：

```text
GET /artifacts/current/correction_index.json
```

训练数据生成任务：

```text
GET /artifacts/current/augmentation_tasks.jsonl
```

每完成一批 TTS/ASR 测试，调用 `POST /batches/{batch_id}` 导入结果，再调用
`POST /releases` 发布。已有基础词不会被自动删除；无权威证据的新词进入
`review_required`，可通过 `/terms/{term}/approve` 人工批准。

## 5. 回滚

```bash
python -m dynamic_lexicon.cli \
  --db runtime/dynamic_lexicon.db \
  --releases-dir runtime/releases \
  rollback --version 1.0.0
```

回滚只切换 `current` 指针，不删除任何历史版本或统计数据。
