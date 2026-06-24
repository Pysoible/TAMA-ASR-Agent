# ASR Domain-Term Agent

一个基于 **Claude Code SDK** 的工具型 agent，专门围绕中文**领域词库**帮助提升语音识别(ASR)质量。
骨架 fork 自时序 harness *RecursiveTime*（沿用其 agent 搭建逻辑、SDK 主循环、MCP 工具机制和前端风格），
但把多节点链替换成一个简单的「对话 + 工具」形态。

目标运行环境：装有 **Qwen-audio 模型 + ms-swift + vLLM + GPU** 的 ModelArts 机器（音频两遍法在那里跑）；
文本类工具（词库 / 纠错）任意机器都能跑。

## 工具

1. **`update_dictionary`（动态更新领域词库）**
   - `stats`：查看词库规模与各领域分布。
   - `ingest`：把候选词送进「启发式粗筛 → 大模型三关判别(领域内 / ASR 易错 / 不过偏) → 自动入库」。
   - `generate`：让大模型按领域自动生成候选词再走同一判别入库。

2. **`recognize_and_correct`（根据领域词库识别并替换成合适的字）**
   - 输入一段 ASR 初步转写文本，先近音检索词库取 top-k 术语，再用大模型做术语级纠错替换（防过度偏置）。
   - **自动领域推断**：不传 `domain` 时（默认 `auto_domain=true`），工具先做一次无过滤检索，从命中词所属领域里推断主导领域，置信就据此再过滤一遍（更聚焦、更少误偏置），召回不足则回退到无过滤。返回里带 `inferred_domain`。
   - 处理**文本**输入（一段初步转写）。

3. **`transcribe_audio`（音频两遍法转写）**
   - 输入音频路径，先裸转写(Pass1) → 词库近音检索 top-k 术语 → 带 hotword 重转写(Pass2)，返回纠正后的最终转写、`pass1_text`/`final_text`/`applied_terms`。
   - 复用 `Audio_asr.py` / `context_asr_twopass.py` 的 vLLM 引擎与 prompt；引擎进程内单例懒加载。
   - 仅在 `ASR_AUDIO_ENABLED=1` 且装有 ms-swift+vLLM+GPU 的机器上可用，否则返回明确的"未启用/未安装"提示。

4. **`evaluate_asr`（批量评测词库收益）**
   - 对评测集音频跑 A=裸转写基线 / B=词库检索注入，返回各组 CER + 术语召回 + 检索命中率。可传 `max_samples` 先小规模验证。同样仅 GPU 机器可用。

## 词库扩充面板（不经 agent 大脑，确定性）

右栏「词库扩充」面板直接调工具、走 DeepSeek 判别，不依赖 Claude 登录态（避开限流）：

- `POST /api/dictionary/ingest` `{terms, dry_run}` — 手动候选词走三关判别入库。
- `POST /api/dictionary/expand` `{domains?, per_domain, dry_run}` — 全/指定领域自动生成候选再判别入库（后台任务，SSE 回报）。

结果（入库/丢弃/重复、新词列表、丢弃原因）通过 SSE 事件 `dictionary` / `dictionary_result` 实时回到前端。

## 文档挖词 + 人工复核入库

右栏「文档挖词」上传 **txt / PDF / Word(.docx) / 图片(jpg·png 等，自动 OCR)** → 后台自动：抽取文本 → 大模型抽候选词 → **并发**判别（不写库）→ 前端跳到「复核界面」。
（文本类直接解码；PDF 用 pypdf；Word 用 python-docx；图片用 RapidOCR 离线中文 OCR。旧版 .doc 请先转 .docx。）

**不限领域 + 新领域对齐国标**：文档挖词用「开放领域」判别——**不限于原 10 个领域**。判别器给出的领域只能取自
「原 10 领域 + GB/T 4754-2017《国民经济行业分类》20 门类」（如医疗→`卫生和社会工作`、IT→`信息传输、软件和信息技术服务业`），
并做规范化映射，避免自创名/口径漂移。属于新领域的候选会标「新领域」徽章、**默认不勾选**，由用户自行决定是否入库
（勾选并确认即在词库里新建该领域类）。手动补词的领域框是可输入的 datalist（10 领域 + 20 门类，也可自定义）。
复核界面里每个候选带状态（判别通过 / 拒绝 / 词库已有）、领域、分数、易混词；用户可勾选要入库的（默认勾选「通过」的），
也能**把判别拒绝的强行勾上**、或**手动补词**（选领域），最后「确认入库」。

- `POST /api/dictionary/extract`（multipart 文件）→ 后台任务，SSE `proposal` / `proposal_ready`。
- `POST /api/dictionary/commit` `{items:[{term,domain,...}]}` → 按用户最终选择写库（含强制添加项），落盘。

## 领域词库浏览

右栏词库统计表里**点击任一领域** → 跳到该领域详情页：显示该领域全部词（词 + 拼音 + 易混词 + 优先级），支持按词/拼音/易混词搜索。

- `GET /api/dictionary/terms?domain=&q=&limit=&offset=`。

底层能力直接复用 `ASR_domainterms` 仓库的代码（`domain_terms` 流水线 + `context_retrieval.EntityRetriever`），
判别/生成/纠错由 DeepSeek 驱动（key 取自 `ASR_domainterms/.env` 的 `DEEPSEEK_API_KEY`）。
agent 主循环由 Claude Code SDK 本机登录态驱动。

## 架构边界

- `backend/asr_agent/agent/`：SDK runner + 消息翻译（复用自 RecursiveTime）。
- `backend/asr_agent/mcp/server.py`：两个工具的 MCP schema 与回调绑定。
- `backend/asr_agent/tools/asr_tools.py`：两个工具的实现，薄封装 `ASR_domainterms` 代码。
- `backend/asr_agent/orchestrator.py`：单会话编排（无节点链）。
- `backend/asr_agent/server.py`：FastAPI 装配 + 静态前端托管 + SSE。
- `frontend/`：简化版前端（对话 + 工具调用卡片 + 词库/纠错面板）。

## 运行

依赖 `ASR_domainterms` 仓库存在于本地（默认 `/Users/panyibo/ASR_domainterms`，可用环境变量
`ASR_DOMAINTERMS_ROOT` 覆盖），且其 `.env` 内有 `DEEPSEEK_API_KEY`。

```bash
uv sync                       # 安装后端依赖（含 Claude Code SDK）

# 命令行自检（不开服务）
uv run asr-agent stats        # 打印词库统计
uv run asr-agent llm-config   # 打印生效的 LLM 配置
uv run asr-agent send "现在词库有多大？"

# 构建前端 + 起服务
cd frontend && npm install && npm run build && cd ..
uv run asr-agent-server       # http://127.0.0.1:4399
```

前端开发模式（热更新，后端需另起）：

```bash
cd frontend && npm run dev    # http://127.0.0.1:5173 （/api 代理到 4399）
```

## 部署到 ModelArts（启用音频两遍法）

音频工具默认关闭。在那台有 Qwen-audio 模型 + ms-swift + vLLM + GPU 的机器上：

```bash
pip install ms-swift vllm          # 若环境尚未安装
export ASR_AUDIO_ENABLED=1
export ASR_MODEL_PATH=/home/ma-user/work/dataset/sjk_data/sjk/model_demo/checkpoint-793-merged
export ASR_AUDIO_DIR=/home/ma-user/work/dataset/sjk_data/ASR_audio
export ASR_GT_JSON=/home/ma-user/work/dataset/sjk_data/ASR_audio/high_frequency_confusable_terms_diverse.json
export ASR_DOMAINTERMS_ROOT=/path/to/ASR_domainterms   # 词库 + context_*/Audio_asr.py 所在仓库
export DEEPSEEK_API_KEY=...        # 词库判别/文本纠错用；也可写进 ASR_domainterms/.env
uv run asr-agent-server
```

音频相关环境变量（均有默认值，默认即原 ModelArts 路径）：

| 变量 | 作用 | 默认 |
|------|------|------|
| `ASR_AUDIO_ENABLED` | 是否加载 vLLM 引擎 | `0`（关闭） |
| `ASR_MODEL_PATH` | Qwen-audio merged checkpoint | ModelArts 路径 |
| `ASR_AUDIO_DIR` | 音频目录（相对路径基准） | ModelArts 路径 |
| `ASR_GT_JSON` | 评测金标准（带 sentence_wav） | ModelArts 路径 |
| `ASR_GPU` | `CUDA_VISIBLE_DEVICES` | `0` |
| `ASR_MAX_MODEL_LEN` / `ASR_MAX_TOKENS` / `ASR_DEFAULT_TOPK` / `ASR_BATCH_SIZE` | 引擎/检索/批大小 | `8192/512/30/16` |

启用后，右栏「音频转写」面板与 `POST /api/asr/transcribe` 可直接用（确定性、不经 agent 大脑），
agent 对话里也可调 `transcribe_audio` / `evaluate_asr`。

> 注：agent 主循环走 Claude Code SDK，需要那台机器能访问 Anthropic 网关且 `claude` CLI 可登录；
> 若 ModelArts 出网受限，文本判别/纠错(DeepSeek)与音频(本地 vLLM)仍可用，但 agent 对话式编排可能不通——
> 此时直接用确定性端点（词库扩充 / 音频转写面板）即可。

## LLM 配置

默认 `authMode=sdk-default`，用本机 `claude` 登录态。要手动指定 API，复制
`config.llm.example.json` 为 `config.llm.json` 并把 `authMode` 改为 `manual`（详见示例文件）。
也支持 `ASR_AGENT_LLM_*` 环境变量。
