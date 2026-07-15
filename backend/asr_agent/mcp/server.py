"""Claude Code SDK MCP server exposing ASR/TAMA agent tools.

Pattern copied from the RecursiveTime harness: each @tool takes an args dict,
calls a Python callback, and returns a JSON text result. Every tool requires an
`intend` field (one short sentence) so the UI can show why it was called.
"""
from __future__ import annotations

import inspect
import json
from typing import Any, Callable

MCP_SERVER_NAME = "asr_agent"


def text_result(value: Any) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}


def _require_intend(schema: dict[str, Any]) -> dict[str, Any]:
    properties = dict(schema.get("properties") or {})
    properties["intend"] = {
        "type": "string",
        "description": "One short sentence describing why this tool is being called now.",
    }
    required = list(schema.get("required") or [])
    if "intend" not in required:
        required.append("intend")
    out = dict(schema)
    out["properties"] = properties
    out["required"] = required
    return out


def _without_intend(args: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in args.items() if key != "intend"}


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def create_asr_mcp_server(
    *,
    update_dictionary: Callable[[dict[str, Any]], Any],
    recognize_and_correct: Callable[[dict[str, Any]], Any],
    tama_process_turn: Callable[[dict[str, Any]], Any] | None = None,
    transcribe_audio: Callable[[dict[str, Any]], Any] | None = None,
    evaluate_asr: Callable[[dict[str, Any]], Any] | None = None,
) -> Any:
    try:
        from claude_agent_sdk import create_sdk_mcp_server, tool
    except Exception:
        return None

    tools: list[Any] = []

    @tool(
        name="update_dictionary",
        description=(
            "动态更新领域词库。mode=stats 返回当前词库规模与各领域分布；"
            "mode=ingest 对给定的候选词跑「启发式粗筛 → 大模型三关判别(领域内 + ASR 易错 + 不过偏) → 自动入库」，"
            "需要 terms 列表；mode=generate 让大模型按领域自动生成候选词再走同一判别入库，"
            "可指定 domains(取自10个领域) 与 per_domain。dry_run=true 只判别不写盘。"
        ),
        input_schema=_require_intend({
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["stats", "ingest", "generate"]},
                "terms": {"type": "array", "items": {"type": "string"},
                          "description": "ingest 模式的候选词列表"},
                "domains": {"type": "array", "items": {"type": "string"},
                            "description": "generate 模式限定的领域（10个领域子集），默认全部"},
                "per_domain": {"type": "integer", "description": "generate 每个领域生成多少候选，默认8"},
                "dry_run": {"type": "boolean", "description": "只判别不写入词库"},
            },
            "required": ["mode"],
        }),
    )
    async def _update_dictionary(args: dict[str, Any]) -> dict[str, Any]:
        return text_result(await _maybe_await(update_dictionary(_without_intend(args))))

    tools.append(_update_dictionary)

    @tool(
        name="recognize_and_correct",
        description=(
            "根据领域词库识别并替换成合适的字。输入一段 ASR 初步转写文本 text，"
            "先用近音检索从词库取出 top_k 个相关专业术语，再用大模型做术语级纠错替换"
            "（只替换发音吻合且明显被识别错的词，不过度偏置）。可选 domain 限定领域、top_k 控制注入数量；"
            "mode=retrieve_only 只返回检索到的候选词、不做纠错。"
        ),
        input_schema=_require_intend({
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "待纠错的 ASR 初步转写文本"},
                "domain": {"type": "string", "description": "可选，强制限定检索领域；不填则工具自动推断"},
                "auto_domain": {"type": "boolean", "description": "未指定 domain 时是否自动推断主导领域并据此过滤，默认 true"},
                "top_k": {"type": "integer", "description": "注入候选术语数量，默认30"},
                "mode": {"type": "string", "enum": ["correct", "retrieve_only"]},
            },
            "required": ["text"],
        }),
    )
    async def _recognize_and_correct(args: dict[str, Any]) -> dict[str, Any]:
        return text_result(await _maybe_await(recognize_and_correct(_without_intend(args))))

    tools.append(_recognize_and_correct)

    if tama_process_turn is not None:
        @tool(
            name="tama_process_turn",
            description=(
                "运行 TAMA: Time-Aware Memory-Augmented ASR Agent 的单轮长语音转写决策流程。"
                "工具会维护/读取 temporal memory，结合 speaker/session/domain/correction memory、n-best/置信度、"
                "TAMA 显式领域候选与 ASR alternatives，生成 suspicious spans、evidence packets、KEEP/RETRIEVE/CORRECT/ASK/WRITE/IGNORE "
                "动作、保守记忆写回和 audit trail。适合长程对话中同一实体随时间漂移、说话人习惯、领域术语和用户纠错反馈的场景。"
            ),
            input_schema=_require_intend({
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "当前 ASR 1-best 转写文本"},
                    "speaker": {"type": "string", "description": "可选，说话人 ID，如 S1/S2"},
                    "session_id": {"type": "string", "description": "会话 ID，用于跨 turn 持久化 temporal memory"},
                    "domain": {"type": "string", "description": "可选，已知领域；不填则自动推断/软提示"},
                    "auto_domain": {"type": "boolean", "description": "未指定 domain 时是否自动推断主导领域，默认 true"},
                    "top_k": {"type": "integer", "description": "TAMA 候选/证据数量上限，默认30"},
                    "mode": {"type": "string", "enum": ["correct", "retrieve_only"]},
                    "nbest": {"type": "array", "items": {"type": "string"}, "description": "可选 ASR n-best 列表，用于不确定性触发"},
                    "confidence": {
                        "type": "object",
                        "additionalProperties": {"type": "number"},
                        "description": "可选 span->confidence 映射；低置信 span 会触发 evidence review",
                    },
                    "memory_items": {"type": "array", "items": {"type": "object"}, "description": "可选外部注入记忆项"},
                    "domain_candidates": {"type": "array", "items": {"type": "string"}, "description": "可选 TAMA 独立领域候选词，不来自旧词库"},
                    "use_legacy_dictionary": {"type": "boolean", "description": "兼容旧 demo 时才开启；默认 false，TAMA 不调用旧领域词库"},
                    "persist_memory": {"type": "boolean", "description": "是否写回会话记忆，默认 true"},
                    "interactive": {"type": "boolean", "description": "歧义时是否允许 ASK 动作"},
                    "user_confirmed": {"type": "boolean", "description": "本轮纠错是否由用户确认，确认后写入 trusted memory"},
                    "corrected_text": {"type": "string", "description": "可选，外部已确认的最终转写"},
                },
                "required": ["text"],
            }),
        )
        async def _tama_process_turn(args: dict[str, Any]) -> dict[str, Any]:
            return text_result(await _maybe_await(tama_process_turn(_without_intend(args))))

        tools.append(_tama_process_turn)

    if transcribe_audio is not None:
        @tool(
            name="transcribe_audio",
            description=(
                "用 Qwen-audio(ms-swift+vLLM)对一个音频文件做两遍法转写：先裸转写(Pass1)，"
                "再用领域词库近音检索出的术语做带 hotword 的重转写(Pass2)，得到纠正后的最终转写。"
                "audio=音频路径(绝对，或相对 ASR_AUDIO_DIR)；two_pass=false 时只做裸转写；"
                "可选 domain 限定领域(不填自动推断)、top_k。仅在装有 GPU+ms-swift+vLLM 且 ASR_AUDIO_ENABLED=1 的机器(ModelArts)上可用。"
            ),
            input_schema=_require_intend({
                "type": "object",
                "properties": {
                    "audio": {"type": "string", "description": "音频文件路径"},
                    "two_pass": {"type": "boolean", "description": "是否两遍法纠错，默认 true"},
                    "domain": {"type": "string", "description": "可选，强制限定领域；不填自动推断"},
                    "auto_domain": {"type": "boolean", "description": "未指定 domain 时是否自动推断，默认 true"},
                    "top_k": {"type": "integer", "description": "注入候选术语数量"},
                },
                "required": ["audio"],
            }),
        )
        async def _transcribe_audio(args: dict[str, Any]) -> dict[str, Any]:
            return text_result(await _maybe_await(transcribe_audio(_without_intend(args))))

        tools.append(_transcribe_audio)

    if evaluate_asr is not None:
        @tool(
            name="evaluate_asr",
            description=(
                "批量评测领域词库对 ASR 的收益：对评测集音频跑 A=裸转写基线 / B=词库检索注入 两组，"
                "返回各组 CER(字错率) 与术语召回，以及检索命中率。用于客观量化词库价值。"
                "默认用 ASR_AUDIO_DIR / ASR_GT_JSON；可传 max_samples 先小规模验证。仅在 GPU 机器上可用。"
            ),
            input_schema=_require_intend({
                "type": "object",
                "properties": {
                    "audio_dir": {"type": "string", "description": "可选，覆盖默认音频目录"},
                    "gt_json": {"type": "string", "description": "可选，覆盖默认金标准评测集(带 sentence_wav)"},
                    "top_k": {"type": "integer"},
                    "max_samples": {"type": "integer", "description": "只评测前 N 条，先验证链路"},
                    "batch_size": {"type": "integer"},
                },
            }),
        )
        async def _evaluate_asr(args: dict[str, Any]) -> dict[str, Any]:
            return text_result(await _maybe_await(evaluate_asr(_without_intend(args))))

        tools.append(_evaluate_asr)

    return create_sdk_mcp_server(name=MCP_SERVER_NAME, version="0.1.0", tools=tools)


def allowed_tool_names() -> list[str]:
    return [
        f"mcp__{MCP_SERVER_NAME}__update_dictionary",
        f"mcp__{MCP_SERVER_NAME}__recognize_and_correct",
        f"mcp__{MCP_SERVER_NAME}__tama_process_turn",
        f"mcp__{MCP_SERVER_NAME}__transcribe_audio",
        f"mcp__{MCP_SERVER_NAME}__evaluate_asr",
    ]
