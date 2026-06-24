"""Audio two-pass ASR tools — Qwen-audio + ms-swift + vLLM (ModelArts).

Migration of the original `context_asr_twopass.py` / `Audio_asr.py` pipeline into
the agent as callable tools:

  transcribe_audio  音频 ─► Pass1 裸转写 ─► 检索词库 top-k ─► Pass2 带 hotword 重转写
  evaluate_asr      批量跑 A(基线)/B(词库检索)/C(金标准) 三组,出 CER + 术语召回

The heavy vLLM engine is loaded lazily as a process-wide singleton and ONLY when
`ASR_AUDIO_ENABLED=1`. On any box without ms-swift/vLLM/GPU these tools return a
clear "not enabled / not installed" message instead of crashing, so the rest of
the agent still runs anywhere. Engine/model/audio paths come from settings.asr
(env-overridable; defaults = the ModelArts paths).
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from asr_agent.settings.asr import read_asr_config
from asr_agent.tools import asr_tools

_ENGINE: Any = None  # (engine, request_config) singleton


def asr_status() -> dict[str, Any]:
    cfg = read_asr_config()
    return {
        "enabled": cfg.enabled,
        "loaded": _ENGINE is not None,
        "model_path": cfg.model_path,
        "audio_dir": cfg.audio_dir,
    }


def _engine():
    """Load the vLLM engine once. Raises a readable error when unavailable."""
    global _ENGINE
    if _ENGINE is not None:
        return _ENGINE

    cfg = read_asr_config()
    if not cfg.enabled:
        raise RuntimeError(
            "音频推理未启用。请在装有 ms-swift + vLLM 的 GPU 机器(ModelArts)上设置环境变量 "
            "ASR_AUDIO_ENABLED=1，并确保 ASR_MODEL_PATH 指向 Qwen-audio merged checkpoint。"
        )

    # These env vars must be set before importing swift (mirrors Audio_asr.py).
    os.environ.setdefault("CUDA_VISIBLE_DEVICES", cfg.gpu)
    os.environ.setdefault("MAX_PIXELS", "1003520")
    os.environ.setdefault("VIDEO_MAX_PIXELS", "50176")
    os.environ.setdefault("FPS_MAX_FRAMES", "12")

    try:
        from swift.llm import RequestConfig, VllmEngine  # noqa: WPS433
    except Exception as exc:  # ms-swift / vLLM not installed
        raise RuntimeError(
            f"未安装 ms-swift / vLLM：{exc}。请在 ModelArts 上 `pip install ms-swift vllm` 后重试。"
        ) from exc

    if not Path(cfg.model_path).exists():
        raise RuntimeError(f"模型路径不存在: {cfg.model_path}（用 ASR_MODEL_PATH 覆盖）")

    engine = VllmEngine(cfg.model_path, max_model_len=cfg.max_model_len)
    request_config = RequestConfig(max_tokens=cfg.max_tokens, temperature=0, stream=False, seed=42)
    _ENGINE = (engine, request_config)
    return _ENGINE


def _resolve_audio(audio: str, cfg) -> Path | None:
    p = Path(audio).expanduser()
    if p.is_absolute() and p.exists():
        return p
    # try relative to the configured audio dir, then to cwd
    for base in (Path(cfg.audio_dir), Path.cwd()):
        cand = (base / audio).resolve()
        if cand.exists():
            return cand
    return p if p.exists() else None


def _infer_one(engine, request_config, audio_path: Path, prompt: str) -> str:
    from swift.llm import InferRequest  # noqa: WPS433

    req = InferRequest(messages=[{"role": "user", "content": prompt}], audios=[str(audio_path)])
    resp = engine.infer([req], request_config)
    if resp and resp[0].choices:
        return (resp[0].choices[0].message.content or "").replace("\n", " ").strip()
    return ""


# ---------------------------------------------------------------------------
# Tool 3: transcribe_audio (single file, two-pass)
# ---------------------------------------------------------------------------
def transcribe_audio(args: dict[str, Any]) -> dict[str, Any]:
    audio = (args.get("audio") or args.get("audio_path") or "").strip()
    if not audio:
        return {"ok": False, "error": "需要音频路径 audio"}

    cfg = read_asr_config()
    path = _resolve_audio(audio, cfg)
    if path is None:
        return {"ok": False, "error": f"找不到音频文件: {audio}（绝对路径，或相对 ASR_AUDIO_DIR={cfg.audio_dir}）"}

    two_pass = bool(args.get("two_pass", True))
    requested_domain = args.get("domain") or None
    auto_domain = bool(args.get("auto_domain", True))
    top_k = int(args.get("top_k", cfg.default_top_k))

    try:
        engine, request_config = _engine()
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    try:
        asr_tools._ensure_importable()
        import context_asr_twopass as cat  # noqa: WPS433
        from domain_terms import config as dt_config  # noqa: WPS433
    except Exception as exc:
        return {"ok": False, "error": f"无法加载两遍法依赖: {exc}"}

    t0 = time.perf_counter()
    try:
        pass1 = _infer_one(engine, request_config, path, cat.PASS1_PROMPT)
    except Exception as exc:
        return {"ok": False, "error": f"Pass1 转写失败: {exc}"}

    out: dict[str, Any] = {
        "ok": True,
        "audio": str(path),
        "pass1_text": pass1,
        "two_pass": two_pass,
    }

    if not two_pass:
        out["final_text"] = pass1
        out["elapsed_sec"] = round(time.perf_counter() - t0, 2)
        return out

    # retrieve (reuse the text-side retriever + domain auto-inference from asr_tools)
    retriever = asr_tools._retriever(str(dt_config.DICT_PATH))
    inferred_domain = None
    used_domain = requested_domain
    if requested_domain:
        retrieved = retriever.retrieve(pass1, domain_label=requested_domain, k=top_k)
    elif auto_domain:
        inferred_domain, raw = asr_tools._infer_domain(retriever, pass1, top_k)
        if inferred_domain:
            filtered = retriever.retrieve(pass1, domain_label=inferred_domain, k=top_k)
            if len(filtered) >= max(3, top_k // 4):
                retrieved, used_domain = filtered, inferred_domain
            else:
                retrieved, inferred_domain = raw[:top_k], None
        else:
            retrieved = raw[:top_k]
    else:
        retrieved = retriever.retrieve(pass1, domain_label=None, k=top_k)

    try:
        pass2_prompt = cat.build_pass2_prompt(retrieved)
        pass2 = _infer_one(engine, request_config, path, pass2_prompt)
    except Exception as exc:
        out["final_text"] = pass1
        out["retrieved"] = retrieved
        out["correction_error"] = str(exc)
        return out

    out.update({
        "requested_domain": requested_domain,
        "inferred_domain": inferred_domain,
        "domain": used_domain,
        "retrieved": retrieved,
        "final_text": pass2,
        "applied_terms": [t for t in retrieved if t in pass2 and t not in pass1],
        "elapsed_sec": round(time.perf_counter() - t0, 2),
    })
    return out


# ---------------------------------------------------------------------------
# Tool 4: evaluate_asr (batch A/B/C metrics) — proves dictionary benefit
# ---------------------------------------------------------------------------
def evaluate_asr(args: dict[str, Any]) -> dict[str, Any]:
    cfg = read_asr_config()
    audio_dir = args.get("audio_dir") or cfg.audio_dir
    gt_json = args.get("gt_json") or cfg.gt_json
    top_k = int(args.get("top_k", cfg.default_top_k))
    max_samples = args.get("max_samples")
    max_samples = int(max_samples) if max_samples else None
    batch_size = int(args.get("batch_size", cfg.batch_size))

    try:
        engine, request_config = _engine()
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    try:
        asr_tools._ensure_importable()
        import context_asr_twopass as cat  # noqa: WPS433
        from context_retrieval import EntityRetriever  # noqa: WPS433
        from domain_terms import config as dt_config  # noqa: WPS433
    except Exception as exc:
        return {"ok": False, "error": f"无法加载评测依赖: {exc}"}

    try:
        gt = cat.load_eval_set(gt_json)
        audios = cat.find_audios(audio_dir, max_samples)
        if not audios:
            return {"ok": False, "error": f"音频目录无音频: {audio_dir}"}
        retriever = EntityRetriever(str(dt_config.DICT_PATH))

        metas = [{"name": ap.name, **gt.get(ap.name, {})} for ap in audios]
        # A: bare transcribe
        pass1 = cat.transcribe_batch(engine, request_config,
                                     [(ap, cat.PASS1_PROMPT) for ap in audios],
                                     batch_size=batch_size, desc="A")
        # B: retrieval-injected
        b_prompts, b_ents = [], []
        for m, p1 in zip(metas, pass1):
            ents = retriever.retrieve(p1, domain_label=None, k=top_k)
            b_ents.append(ents)
            b_prompts.append(cat.build_pass2_prompt(ents))
        pass2 = cat.transcribe_batch(engine, request_config, list(zip(audios, b_prompts)),
                                     batch_size=batch_size, desc="B")
    except Exception as exc:
        return {"ok": False, "error": f"评测推理失败: {exc}"}

    # metrics (reuse Audio_asr's cer/norm)
    from Audio_asr import cer, norm  # noqa: WPS433

    def _group_metrics(preds):
        tot_edit = tot_ref = hit = tot = 0
        for m, pred in zip(metas, preds):
            gt_text, term = m.get("text", ""), m.get("term", "")
            if gt_text:
                ng = norm(gt_text)
                tot_edit += round(cer(gt_text, pred) * len(ng))
                tot_ref += len(ng)
            if term:
                tot += 1
                hit += 1 if norm(term) in norm(pred) else 0
        return {
            "cer": round(tot_edit / tot_ref, 4) if tot_ref else 0.0,
            "term_recall": round(hit / tot, 4) if tot else 0.0,
            "term_hit": hit, "term_total": tot,
        }

    r_hit = sum(1 for m, ents in zip(metas, b_ents) if m.get("term") and cat.norm(m["term"]) in {cat.norm(e) for e in ents})
    r_tot = sum(1 for m in metas if m.get("term"))
    return {
        "ok": True,
        "n_audio": len(audios),
        "top_k": top_k,
        "retrieval_hit_rate": round(r_hit / r_tot, 4) if r_tot else 0.0,
        "A_baseline": _group_metrics(pass1),
        "B_retrieved": _group_metrics(pass2),
    }
