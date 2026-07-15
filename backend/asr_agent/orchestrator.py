from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from asr_agent.agent.sdk_runner import SdkRunner, SdkRunnerConfig
from asr_agent.agent.translate import collapse_tool_parts, filter_display_parts
from asr_agent.mcp.server import allowed_tool_names, create_asr_mcp_server
from asr_agent.prompts import build_system_prompt
from asr_agent.schema import Part
from asr_agent.settings.llm import (
    build_sdk_invocation_config,
    mask_llm_config,
    read_effective_llm_config,
)
from asr_agent.state.jsonl import read_jsonl
from asr_agent.state.message_log import MessageLog
from asr_agent.tools import asr_tools, audio_asr


def _asr_observation_from_audio_result(asr_result: dict[str, Any]) -> dict[str, Any]:
    """Normalize raw ASR output into the observation consumed by TAMA."""
    text = str(
        asr_result.get("final_text")
        or asr_result.get("pass1_text")
        or asr_result.get("text")
        or ""
    ).strip()
    nbest = asr_result.get("nbest") or asr_result.get("alternatives") or []
    confidence = asr_result.get("confidence") or asr_result.get("token_confidence") or {}
    timestamps = asr_result.get("timestamps") or asr_result.get("segments") or []
    return {
        "text": text,
        "pass1_text": asr_result.get("pass1_text"),
        "nbest": nbest,
        "confidence": confidence,
        "timestamps": timestamps,
        "speaker": asr_result.get("speaker"),
        "speaker_segments": asr_result.get("speaker_segments") or asr_result.get("diarization") or [],
        "domain": asr_result.get("domain") or asr_result.get("inferred_domain") or asr_result.get("requested_domain"),
        "domain_candidates": asr_result.get("domain_candidates") or [],
        "audio_path": asr_result.get("audio"),
        "two_pass": asr_result.get("two_pass"),
        "source": asr_result.get("source") or "asr_model",
    }


def _demo_asr_result(audio: str | None, domain_memory: list[str]) -> dict[str, Any]:
    """Deterministic demo observation for machines without a live ASR model."""
    candidates = domain_memory or ["Qwen-Audio", "LoRA"]
    return {
        "ok": True,
        "source": "demo_asr_observation",
        "audio": audio,
        "pass1_text": "Let's try Q word audio for the baseline. Now we can apply Laura fine-tuning.",
        "final_text": "Let's try Q word audio for the baseline. Now we can apply Laura fine-tuning.",
        "nbest": [
            "Let's try Qwen-Audio for the baseline. Now we can apply LoRA fine-tuning.",
            "Let's try Q word audio for the baseline. Now we can apply Laura fine-tuning.",
        ],
        "confidence": {
            "Q word audio": 0.38,
            "Laura": 0.42,
        },
        "timestamps": [
            {"text": "Q word audio", "start": 0.84, "end": 1.46, "confidence": 0.38},
            {"text": "Laura", "start": 4.12, "end": 4.54, "confidence": 0.42},
        ],
        "speaker": "S1",
        "speaker_segments": [
            {"speaker": "S1", "start": 0.0, "end": 2.6},
            {"speaker": "S2", "start": 2.6, "end": 5.2},
        ],
        "domain": "AI",
        "domain_candidates": candidates,
        "two_pass": False,
    }


class AsrAgentOrchestrator:
    """Single-session orchestrator: one Claude Code SDK runner with two MCP tools.

    No node chain, no knowledge graph — just a chat loop where the agent can call
    update_dictionary / recognize_and_correct.
    """

    def __init__(self, workspace_path: Path, *, dry_run: bool = False, locale: str = "zh") -> None:
        self.workspace_path = workspace_path
        self.dry_run = dry_run
        self.locale = locale
        self.main_log_path = workspace_path / "logs" / "main.jsonl"
        self._runner: SdkRunner | None = None
        self._event_sink: Callable[[str, dict[str, Any]], None] | None = None
        self._last_dictionary_result: dict[str, Any] | None = None
        self._last_proposal: dict[str, Any] | None = None
        self._last_text_correct_result: dict[str, Any] | None = None
        self._last_tts_result: dict[str, Any] | None = None

    # ---- lifecycle ---------------------------------------------------------
    def initialize(self, reporter: Callable[[str], None] | None = None) -> None:
        (self.workspace_path / "logs").mkdir(parents=True, exist_ok=True)
        if reporter:
            reporter(f"工作区已就绪: {self.workspace_path}")
            reporter("TAMA audio-first workspace ready")

    def set_realtime_event_sink(self, sink: Callable[[str, dict[str, Any]], None]) -> None:
        self._event_sink = sink

    # ---- runner ------------------------------------------------------------
    def _build_runner(self) -> SdkRunner:
        sdk_config = build_sdk_invocation_config(read_effective_llm_config(self.workspace_path))
        mcp_server = create_asr_mcp_server(
            update_dictionary=asr_tools.update_dictionary,
            recognize_and_correct=asr_tools.recognize_and_correct,
            tama_process_turn=asr_tools.tama_process_turn,
            transcribe_audio=audio_asr.transcribe_audio,
            evaluate_asr=audio_asr.evaluate_asr,
        )
        if mcp_server is None:
            raise RuntimeError(
                "Claude Code SDK 未安装或不可用，无法创建 MCP server。请先在项目根目录运行 `uv sync`。"
            )
        return SdkRunner(SdkRunnerConfig(
            cwd=self.workspace_path,
            system_prompt=build_system_prompt(str(self.workspace_path), self.locale),
            allowed_tools=allowed_tool_names(),
            model=sdk_config.model,
            env=sdk_config.env,
            extra_args=sdk_config.extra_args,
            mcp_server=mcp_server,
            log=MessageLog(self.main_log_path),
            on_part=self._on_part,
        ))

    def _on_part(self, part: Part) -> None:
        if self._event_sink:
            self._event_sink("part", {"part": part})

    # ---- actions -----------------------------------------------------------
    async def send_main_user_message(self, text: str) -> None:
        if self._runner is None:
            self._runner = self._build_runner()
        await self._runner.send_with_user_echo(text)

    async def interrupt_current(self, reason: str | None = None) -> dict[str, Any]:
        if self._runner is not None:
            await self._runner.interrupt()
        return {"target": "main", "reason": reason, "running": self.is_running()}

    # ---- reads -------------------------------------------------------------
    def get_main_parts(self) -> list[dict[str, Any]]:
        parts = collapse_tool_parts(read_jsonl(self.main_log_path))
        return filter_display_parts(parts)

    def is_running(self) -> bool:
        return self._runner is not None and self._runner.is_running

    def get_llm_config(self) -> dict[str, Any]:
        return mask_llm_config(read_effective_llm_config(self.workspace_path))

    def get_dictionary_stats(self) -> dict[str, Any]:
        return asr_tools.dictionary_stats()

    def get_asr_status(self) -> dict[str, Any]:
        return audio_asr.asr_status()

    async def run_transcribe(self, params: dict[str, Any]) -> dict[str, Any]:
        """Deterministic audio two-pass transcription (off the agent brain)."""
        import asyncio

        return await asyncio.to_thread(audio_asr.transcribe_audio, params)

    async def run_tama_turn(self, params: dict[str, Any]) -> dict[str, Any]:
        """Run one structured TAMA decision turn off-thread."""
        import asyncio

        return await asyncio.to_thread(asr_tools.tama_process_turn, params)

    async def run_tama_audio_turn(self, params: dict[str, Any]) -> dict[str, Any]:
        """Run audio-first TAMA: audio ASR observation, then agentic decision."""
        import asyncio

        def _work() -> dict[str, Any]:
            audio = params.get("audio") or params.get("audio_path")
            domain_memory = list(params.get("domain_memory") or params.get("domain_candidates") or [])
            if params.get("demo_asr"):
                asr_result = _demo_asr_result(str(audio or ""), domain_memory)
            else:
                asr_result = audio_asr.transcribe_audio({
                    "audio": audio,
                    "two_pass": params.get("two_pass", False),
                    "domain": params.get("domain"),
                    "top_k": params.get("top_k"),
                })
            observation = _asr_observation_from_audio_result(asr_result)
            if not asr_result.get("ok"):
                return {
                    "ok": False,
                    "mode": "audio_first",
                    "audio": params.get("audio") or params.get("audio_path"),
                    "asr_result": asr_result,
                    "asr_observation": observation,
                    "error": asr_result.get("error", "ASR failed"),
                }
            if not observation["text"]:
                return {
                    "ok": False,
                    "mode": "audio_first",
                    "audio": asr_result.get("audio") or params.get("audio"),
                    "asr_result": asr_result,
                    "asr_observation": observation,
                    "error": "ASR returned no transcript",
                }

            tama_params = {
                "text": observation["text"],
                "session_id": params.get("session_id") or "default",
                "speaker": params.get("speaker") or observation.get("speaker"),
                "domain": params.get("domain") or observation.get("domain"),
                "domain_candidates": domain_memory or observation.get("domain_candidates") or [],
                "nbest": observation.get("nbest") or [],
                "confidence": observation.get("confidence") or {},
                "persist_memory": params.get("persist_memory", True),
                "interactive": params.get("interactive", False),
                "user_confirmed": params.get("user_confirmed", False),
                "top_k": params.get("top_k", 30),
            }
            tama_result = asr_tools.tama_process_turn(tama_params)
            return {
                "ok": bool(tama_result.get("ok")),
                "mode": "audio_first",
                "audio": asr_result.get("audio") or params.get("audio"),
                "asr_result": asr_result,
                "asr_observation": observation,
                "tama_result": tama_result,
                "final_text": tama_result.get("final_text") or observation["text"],
            }

        return await asyncio.to_thread(_work)

    def get_last_dictionary_result(self) -> dict[str, Any] | None:
        return self._last_dictionary_result

    def get_domain_terms(self, domain: str, q: str = "", limit: int = 1000, offset: int = 0) -> dict[str, Any]:
        return asr_tools.list_domain_terms(domain, q=q, limit=limit, offset=offset)

    def get_last_proposal(self) -> dict[str, Any] | None:
        return self._last_proposal

    def get_last_text_correct_result(self) -> dict[str, Any] | None:
        return self._last_text_correct_result

    async def run_text_correct(self, text: str, domain: str | None = None, top_k: int = 30) -> dict[str, Any]:
        """Run text correction with diff off-thread, deterministically."""
        import asyncio

        def _work() -> dict[str, Any]:
            return asr_tools.correct_text_with_diff(text, domain=domain, top_k=top_k)

        result = await asyncio.to_thread(_work)
        self._last_text_correct_result = result
        return result

    async def run_text_correct_judge(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        """Preview domain judgment for text correction terms (no commit)."""
        import asyncio

        def _work():
            return asr_tools.judge_terms_preview(items)

        return await asyncio.to_thread(_work)

    async def run_text_correct_commit(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        """Commit corrections to the domain dictionary with LLM domain judging."""
        import asyncio

        def _work():
            return asr_tools.judge_and_commit_terms(items)

        return await asyncio.to_thread(_work)

    def get_last_tts_result(self) -> dict[str, Any] | None:
        return self._last_tts_result

    async def run_tts_generate(self, params: dict[str, Any]) -> dict[str, Any]:
        """Run TTS generation pipeline off-thread."""
        import asyncio

        def _work() -> dict[str, Any]:
            return asr_tools.expand_terms_to_audio(
                domains=params.get("domains"),
                per_domain=int(params.get("per_domain", 10)),
                output_dir=params.get("output_dir"),
                voice=str(params.get("voice", "zh-CN-XiaoxiaoNeural")),
                concurrency=int(params.get("concurrency", 4)),
            )

        result = await asyncio.to_thread(_work)
        self._last_tts_result = result
        return result

    def get_tts_voices(self) -> list[dict[str, str]]:
        return asr_tools.list_tts_voices()

    async def run_tts_generate_selected(self, params: dict[str, Any]) -> dict[str, Any]:
        """Run TTS generation for a specific list of terms."""
        import asyncio

        def _work() -> dict[str, Any]:
            return asr_tools.expand_selected_terms_to_audio(
                terms=params.get("terms", []),
                output_dir=params.get("output_dir"),
                voice=str(params.get("voice", "zh-CN-XiaoxiaoNeural")),
                concurrency=int(params.get("concurrency", 4)),
            )

        result = await asyncio.to_thread(_work)
        self._last_tts_result = result
        return result

    async def run_extract(self, filename: str, content: bytes) -> dict[str, Any]:
        """Extract candidate terms from an uploaded doc and judge them (no writes)."""
        import asyncio

        def _work() -> dict[str, Any]:
            try:
                text = asr_tools.extract_text_from_upload(filename, content)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
            candidates = asr_tools.extract_candidates_from_text(text)
            if not candidates:
                return {"ok": True, "filename": filename, "text_chars": len(text),
                        "n_extracted": 0, "candidates": [], "note": "未抽到候选词"}
            review = asr_tools.review_candidates(candidates, open_domain=True)
            if not review.get("ok"):
                return review
            review.update({"filename": filename, "text_chars": len(text), "n_extracted": len(candidates)})
            return review

        result = await asyncio.to_thread(_work)
        self._last_proposal = result
        return result

    async def run_commit(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        import asyncio

        result = await asyncio.to_thread(asr_tools.commit_terms, items)
        return result

    async def run_dictionary_op(self, params: dict[str, Any]) -> dict[str, Any]:
        """Run update_dictionary (ingest/generate) off-thread, deterministically.

        Used by the dedicated 词库扩充 panel — it does NOT go through the agent
        brain, so it works even when the SDK login is rate-limited.
        """
        import asyncio

        result = await asyncio.to_thread(asr_tools.update_dictionary, params)
        result["_op"] = params.get("mode")
        self._last_dictionary_result = result
        return result
