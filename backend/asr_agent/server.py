from __future__ import annotations

import asyncio
import os
import re
import socket
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from asr_agent.api.realtime import RealtimeEvent, RealtimeEventBroker
from asr_agent.orchestrator import AsrAgentOrchestrator
from asr_agent.paths import default_workspace_path, frontend_root


class SendRequest(BaseModel):
    text: str


class InterruptRequest(BaseModel):
    reason: str | None = None


class DictIngestRequest(BaseModel):
    terms: list[str]
    dry_run: bool = False


class DictExpandRequest(BaseModel):
    domains: list[str] | None = None
    per_domain: int = 6
    dry_run: bool = False


class TranscribeRequest(BaseModel):
    audio: str
    two_pass: bool = True
    domain: str | None = None
    top_k: int | None = None


class TextCorrectRequest(BaseModel):
    text: str
    domain: str | None = None
    top_k: int = 30


class TamaTurnRequest(BaseModel):
    text: str
    session_id: str = "default"
    speaker: str | None = None
    domain: str | None = None
    nbest: list[str] = Field(default_factory=list)
    confidence: dict[str, float] = Field(default_factory=dict)
    persist_memory: bool = True
    interactive: bool = False
    user_confirmed: bool = False
    corrected_text: str | None = None
    use_legacy_dictionary: bool = False
    top_k: int = 30


class TextCorrectCommitRequest(BaseModel):
    items: list[dict[str, Any]]

class TtsGenerateRequest(BaseModel):
    domains: list[str] | None = None
    per_domain: int = 10
    output_dir: str | None = None
    voice: str = "zh-CN-XiaoxiaoNeural"
    concurrency: int = 4

class TtsGenerateSelectedRequest(BaseModel):
    terms: list[str]
    output_dir: str | None = None
    voice: str = "zh-CN-XiaoxiaoNeural"
    concurrency: int = 4

class TextCorrectJudgeRequest(BaseModel):
    items: list[dict[str, Any]]

class CommitRequest(BaseModel):
    items: list[dict[str, Any]]


def create_app() -> FastAPI:
    workspace_path = default_workspace_path()
    dry_run = os.getenv("ASR_AGENT_DRY_RUN") == "true"
    frontend = frontend_root()
    web_root = frontend / "dist" if (frontend / "dist").exists() else frontend

    orchestrator = AsrAgentOrchestrator(workspace_path, dry_run=dry_run, locale="zh")
    orchestrator.initialize(reporter=lambda m: print(m, flush=True))
    _print_ready_urls()

    app = FastAPI(title="ASR Domain-Term Agent")
    realtime = RealtimeEventBroker()
    orchestrator.set_realtime_event_sink(realtime.publish)
    app.state.orchestrator = orchestrator
    app.state.realtime = realtime
    app.state.run_task = None
    app.state.dict_task = None
    app.state.proposal_task = None
    app.state.text_correct_task = None
    app.state.tts_task = None

    @app.middleware("http")
    async def no_store_cache(request: Any, call_next: Any) -> Any:
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(Exception)
    async def unhandled_exception(_request: Any, exc: Exception) -> JSONResponse:
        return JSONResponse({"error": _format_exception(exc)}, status_code=500)

    def _bootstrap() -> dict[str, Any]:
        return {
            "mainParts": orchestrator.get_main_parts(),
            "llmConfig": orchestrator.get_llm_config(),
            "dictionaryStats": orchestrator.get_dictionary_stats(),
            "dictionaryResult": orchestrator.get_last_dictionary_result(),
            "proposal": orchestrator.get_last_proposal(),
            "asrStatus": orchestrator.get_asr_status(),
            "dryRun": dry_run,
            "runtime": {
                "running": _task_running(app.state.run_task) or orchestrator.is_running(),
                "dictionaryRunning": _task_running(app.state.dict_task),
                "proposalRunning": _task_running(app.state.proposal_task),
            "textCorrectRunning": _task_running(app.state.text_correct_task),
            "textCorrectResult": orchestrator.get_last_text_correct_result(),
            "ttsRunning": _task_running(app.state.tts_task),
            "ttsResult": orchestrator.get_last_tts_result(),
            "ttsVoices": orchestrator.get_tts_voices(),
            },
        }

    @app.get("/api/bootstrap")
    async def bootstrap() -> dict[str, Any]:
        return _bootstrap()

    @app.get("/api/main-log")
    async def main_log() -> list[dict[str, Any]]:
        return orchestrator.get_main_parts()

    @app.get("/api/llm-config")
    async def llm_config() -> dict[str, Any]:
        return orchestrator.get_llm_config()

    @app.get("/api/dictionary-stats")
    async def dictionary_stats() -> dict[str, Any]:
        return orchestrator.get_dictionary_stats()

    @app.get("/api/events")
    async def events(request: Request) -> StreamingResponse:
        async def stream():
            queue = realtime.subscribe()
            try:
                snapshot = RealtimeEvent(0, "bootstrap_snapshot", {"bootstrap": _bootstrap()})
                yield snapshot.as_sse()
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=15.0)
                    except (TimeoutError, asyncio.TimeoutError):
                        yield ": keepalive\n\n"
                        continue
                    yield event.as_sse()
            finally:
                realtime.unsubscribe(queue)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/send")
    async def send(request: SendRequest) -> dict[str, Any]:
        text = request.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="text required")
        current = app.state.run_task
        if current is not None and not current.done():
            raise HTTPException(status_code=409, detail="agent 正在处理上一条消息")
        app.state.run_task = asyncio.create_task(_run_turn(orchestrator, text, realtime))
        realtime.publish("live", {"running": True})
        return {"accepted": True, "bootstrap": _bootstrap()}

    @app.post("/api/interrupt")
    async def interrupt(request: InterruptRequest) -> dict[str, Any]:
        try:
            result = await orchestrator.interrupt_current(request.reason)
        except Exception as exc:
            result = {"target": "unknown", "error": str(exc)}
        realtime.publish("live", {"running": orchestrator.is_running()})
        return {"result": result, "bootstrap": _bootstrap()}

    def _start_dict_op(params: dict[str, Any]) -> bool:
        current = app.state.dict_task
        if current is not None and not current.done():
            return False
        app.state.dict_task = asyncio.create_task(_run_dict_op(orchestrator, params, realtime))
        realtime.publish("dictionary", {"running": True})
        return True

    @app.post("/api/dictionary/ingest")
    async def dictionary_ingest(request: DictIngestRequest) -> dict[str, Any]:
        terms = [t.strip() for t in request.terms if t and t.strip()]
        if not terms:
            raise HTTPException(status_code=400, detail="需要至少一个候选词")
        accepted = _start_dict_op({"mode": "ingest", "terms": terms, "dry_run": request.dry_run})
        if not accepted:
            raise HTTPException(status_code=409, detail="词库任务正在运行，请稍候")
        return {"accepted": True, "bootstrap": _bootstrap()}

    @app.post("/api/dictionary/expand")
    async def dictionary_expand(request: DictExpandRequest) -> dict[str, Any]:
        params: dict[str, Any] = {"mode": "generate", "per_domain": request.per_domain, "dry_run": request.dry_run}
        if request.domains:
            params["domains"] = request.domains
        accepted = _start_dict_op(params)
        if not accepted:
            raise HTTPException(status_code=409, detail="词库任务正在运行，请稍候")
        return {"accepted": True, "bootstrap": _bootstrap()}

    @app.get("/api/dictionary/terms")
    async def dictionary_terms(domain: str, q: str = "", limit: int = 1000, offset: int = 0) -> dict[str, Any]:
        return orchestrator.get_domain_terms(domain, q=q, limit=limit, offset=offset)

    @app.post("/api/dictionary/extract")
    async def dictionary_extract(file: UploadFile = File(...)) -> dict[str, Any]:
        current = app.state.proposal_task
        if current is not None and not current.done():
            raise HTTPException(status_code=409, detail="已有文档正在挖词，请稍候")
        content = await file.read()
        filename = file.filename or "upload.txt"
        app.state.proposal_task = asyncio.create_task(_run_extract(orchestrator, filename, content, realtime))
        realtime.publish("proposal", {"running": True})
        return {"accepted": True, "filename": filename, "bootstrap": _bootstrap()}

    @app.get("/api/dictionary/tts-audio")
    async def tts_audio(file: str = "") -> Any:
        """Serve a generated audio file from the TTS output directory."""
        if not file:
            raise HTTPException(status_code=400, detail="需要 file 参数")
        tts_result_data = orchestrator.get_last_tts_result()
        if not tts_result_data or not tts_result_data.get("ok"):
            raise HTTPException(status_code=404, detail="没有 TTS 生成结果")
        output_dir = tts_result_data.get("output_dir", "")
        # Only allow paths within the output directory
        audio_path = (Path(output_dir) / file).resolve()
        if not str(audio_path).startswith(str(Path(output_dir).resolve())):
            raise HTTPException(status_code=403, detail="路径非法")
        if not audio_path.exists():
            raise HTTPException(status_code=404, detail="音频文件不存在")
        return FileResponse(audio_path, media_type="audio/mpeg")

    @app.get("/api/dictionary/tts-result")
    async def tts_result() -> dict[str, Any]:
        result = orchestrator.get_last_tts_result()
        if not result:
            raise HTTPException(status_code=404, detail="没有 TTS 生成结果")
        return result

    @app.post("/api/text/correct")
    async def text_correct(request: TextCorrectRequest) -> dict[str, Any]:
        text = request.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="text required")
        current = app.state.text_correct_task
        if current is not None and not current.done():
            raise HTTPException(status_code=409, detail="已有文本纠错任务在运行")
        app.state.text_correct_task = asyncio.create_task(
            _run_text_correct(orchestrator, text, request.domain, request.top_k, realtime)
        )
        realtime.publish("text_correct", {"running": True})
        return {"accepted": True, "bootstrap": _bootstrap()}

    @app.post("/api/tama/process-turn")
    async def tama_process_turn(request: TamaTurnRequest) -> dict[str, Any]:
        text = request.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="text required")
        params = request.model_dump()
        params["text"] = text
        return await orchestrator.run_tama_turn(params)

    @app.post("/api/tama/process-audio")
    async def tama_process_audio(
        file: UploadFile = File(...),
        session_id: str = Form("default"),
        speaker: str | None = Form(None),
        domain: str | None = Form(None),
        persist_memory: bool = Form(True),
        interactive: bool = Form(True),
        two_pass: bool = Form(False),
        demo_asr: bool = Form(False),
        domain_memory: str = Form(""),
        top_k: int = Form(30),
    ) -> dict[str, Any]:
        audio_path = await _save_uploaded_audio(workspace_path, file)
        params: dict[str, Any] = {
            "audio": str(audio_path),
            "session_id": session_id or "default",
            "speaker": speaker or None,
            "domain": domain or None,
            "persist_memory": persist_memory,
            "interactive": interactive,
            "two_pass": two_pass,
            "demo_asr": demo_asr,
            "domain_memory": _parse_domain_memory(domain_memory),
            "top_k": top_k,
        }
        result = await orchestrator.run_tama_audio_turn(params)
        return result

    @app.post("/api/text/correct-judge")
    async def text_correct_judge(request: TextCorrectJudgeRequest) -> dict[str, Any]:
        """Preview domain judgment for text correction terms without committing."""
        if not request.items:
            raise HTTPException(status_code=400, detail="没有要判别的术语")
        result = await orchestrator.run_text_correct_judge(request.items)
        return {"result": result}

    @app.post("/api/text/correct-commit")
    async def text_correct_commit(request: TextCorrectCommitRequest) -> dict[str, Any]:
        if not request.items:
            raise HTTPException(status_code=400, detail="没有要入库的词")
        result = await orchestrator.run_text_correct_commit(request.items)
        realtime.publish("live", {"running": orchestrator.is_running()})
        return {"result": result, "bootstrap": _bootstrap()}

    @app.get("/api/dictionary/tts-voices")
    async def tts_voices() -> list[dict[str, str]]:
        return orchestrator.get_tts_voices()

    @app.post("/api/dictionary/tts-generate")
    async def tts_generate(request: TtsGenerateRequest) -> dict[str, Any]:
        current = app.state.tts_task
        if current is not None and not current.done():
            raise HTTPException(status_code=409, detail="已有 TTS 生成任务在运行")
        params = {
            "domains": request.domains,
            "per_domain": request.per_domain,
            "output_dir": request.output_dir,
            "voice": request.voice,
            "concurrency": request.concurrency,
        }
        app.state.tts_task = asyncio.create_task(_run_tts_generate(orchestrator, params, realtime))
        realtime.publish("tts_generate", {"running": True})
        return {"accepted": True, "bootstrap": _bootstrap()}

    @app.post("/api/dictionary/tts-generate-selected")
    async def tts_generate_selected(request: TtsGenerateSelectedRequest) -> dict[str, Any]:
        current = app.state.tts_task
        if current is not None and not current.done():
            raise HTTPException(status_code=409, detail="已有 TTS 生成任务在运行")
        params = {
            "terms": request.terms,
            "output_dir": request.output_dir,
            "voice": request.voice,
            "concurrency": request.concurrency,
        }
        app.state.tts_task = asyncio.create_task(_run_tts_generate(orchestrator, params, realtime))
        realtime.publish("tts_generate", {"running": True})
        return {"accepted": True, "bootstrap": _bootstrap()}

    @app.post("/api/dictionary/commit")
    async def dictionary_commit(request: CommitRequest) -> dict[str, Any]:
        if not request.items:
            raise HTTPException(status_code=400, detail="没有要入库的词")
        result = await orchestrator.run_commit(request.items)
        realtime.publish("live", {"running": orchestrator.is_running()})
        return {"result": result, "bootstrap": _bootstrap()}

    @app.post("/api/asr/transcribe")
    async def asr_transcribe(request: TranscribeRequest) -> dict[str, Any]:
        params: dict[str, Any] = {"audio": request.audio, "two_pass": request.two_pass}
        if request.domain:
            params["domain"] = request.domain
        if request.top_k:
            params["top_k"] = request.top_k
        result = await orchestrator.run_transcribe(params)
        return {"result": result, "bootstrap": _bootstrap()}

    if web_root.exists():
        assets_root = web_root / "assets"
        if assets_root.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_root)), name="assets")

        @app.get("/{full_path:path}")
        async def static_files(full_path: str) -> FileResponse:
            target = (web_root / (full_path or "index.html")).resolve()
            if not str(target).startswith(str(web_root.resolve())):
                raise HTTPException(status_code=403, detail="Forbidden")
            if target.is_dir():
                target = target / "index.html"
            if not target.exists():
                target = web_root / "index.html"
            return FileResponse(target)

    return app


async def _run_turn(orchestrator: AsrAgentOrchestrator, text: str, realtime: RealtimeEventBroker) -> None:
    try:
        await orchestrator.send_main_user_message(text)
    except Exception as exc:
        message = str(exc)
        if "Interrupted by user" not in message:
            realtime.publish("error", {"message": message})
            print(f"[error] {message}", flush=True)
    finally:
        realtime.publish("live", {"running": orchestrator.is_running()})


async def _run_extract(orchestrator: AsrAgentOrchestrator, filename: str, content: bytes, realtime: RealtimeEventBroker) -> None:
    try:
        result = await orchestrator.run_extract(filename, content)
        realtime.publish("proposal_ready", {"proposal": result})
    except Exception as exc:
        realtime.publish("error", {"message": f"文档挖词失败: {exc}"})
        print(f"[extract error] {exc}", flush=True)
    finally:
        realtime.publish("proposal", {"running": False})


async def _run_tts_generate(orchestrator: AsrAgentOrchestrator, params: dict[str, Any], realtime: RealtimeEventBroker) -> None:
    """Run TTS generation pipeline. Supports both domain-mode and selected-terms mode."""
    try:
        if "terms" in params:
            result = await orchestrator.run_tts_generate_selected(params)
        else:
            result = await orchestrator.run_tts_generate(params)
        realtime.publish("tts_ready", {"result": result})
    except Exception as exc:
        realtime.publish("error", {"message": f"TTS 生成失败: {exc}"})
        print(f"[tts error] {exc}", flush=True)
    finally:
        realtime.publish("tts_generate", {"running": False})


async def _run_text_correct(orchestrator: AsrAgentOrchestrator, text: str, domain: str | None, top_k: int, realtime: RealtimeEventBroker) -> None:
    """Run text correction off-thread and publish the result."""
    try:
        result = await orchestrator.run_text_correct(text, domain=domain, top_k=top_k)
        realtime.publish("text_correct_ready", {"result": result})
    except Exception as exc:
        realtime.publish("error", {"message": f"文本纠错失败: {exc}"})
        print(f"[text_correct error] {exc}", flush=True)
    finally:
        realtime.publish("text_correct", {"running": False})


async def _run_dict_op(orchestrator: AsrAgentOrchestrator, params: dict[str, Any], realtime: RealtimeEventBroker) -> None:
    try:
        result = await orchestrator.run_dictionary_op(params)
        realtime.publish("dictionary_result", {"result": result})
    except Exception as exc:
        realtime.publish("error", {"message": f"词库操作失败: {exc}"})
        print(f"[dict error] {exc}", flush=True)
    finally:
        realtime.publish("dictionary", {"running": False})


def _task_running(task: Any) -> bool:
    return task is not None and not task.done()


def _format_exception(exc: Exception) -> str:
    try:
        if isinstance(exc, BaseExceptionGroup):  # type: ignore[name-defined]
            messages = [str(item) for item in exc.exceptions if str(item)]
            return "; ".join(messages) or str(exc)
    except NameError:
        pass
    return str(exc) or exc.__class__.__name__


def _parse_domain_memory(value: str) -> list[str]:
    seen: set[str] = set()
    terms: list[str] = []
    for raw in re.split(r"[\n,，、;；]+", value or ""):
        term = raw.strip()
        key = term.lower()
        if not term or key in seen:
            continue
        seen.add(key)
        terms.append(term)
    return terms


async def _save_uploaded_audio(workspace_path: Path, file: UploadFile) -> Path:
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", file.filename or "audio.wav").strip("._")
    if not safe_name:
        safe_name = "audio.wav"
    target_dir = workspace_path / "uploads" / "tama_audio"
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(safe_name).stem or "audio"
    suffix = Path(safe_name).suffix or ".wav"
    target = target_dir / safe_name
    counter = 1
    while target.exists():
        target = target_dir / f"{stem}-{counter}{suffix}"
        counter += 1

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="empty audio file")
    target.write_bytes(content)
    return target


def _print_ready_urls() -> None:
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "4399"))
    print(f"ASR Agent web UI ready: http://{host}:{port}", flush=True)
    if host in {"0.0.0.0", "::"}:
        lan = _best_effort_lan_host()
        if lan:
            print(f"LAN access URL: http://{lan}:{port}", flush=True)


def _best_effort_lan_host() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            host = sock.getsockname()[0]
            return host if host and not host.startswith("127.") else None
    except OSError:
        return None


def main() -> None:
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "4399"))
    print(f"Workspace: {default_workspace_path()}")
    print("Initializing ASR Domain-Term Agent backend ...")
    uvicorn.run("asr_agent.server:create_app", host=host, port=port, factory=True)


if __name__ == "__main__":
    main()
