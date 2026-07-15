from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_tama_workspace_has_persistent_zh_en_toggle() -> None:
    source = (ROOT / "frontend" / "src" / "main.ts").read_text(encoding="utf-8")

    assert "type UiLanguage = 'zh' | 'en'" in source
    assert "asr-agent-ui-language" in source
    assert "function languageToggle" in source
    assert "中文" in source
    assert "EN" in source
    assert "时序 ASR 决策工作台" in source
    assert "Temporal ASR Decision Workspace" in source
    assert "为什么是 Agent" not in source
    assert "WHY AGENT" not in source
    assert "state.view !== 'tama' && state.dict?.ok" in source
    assert "tamaShowLegacyTools" in source
    assert "Demo ASR observation" in source
    assert "TAMA domain memory" in source
    assert "Debug override only" in source
