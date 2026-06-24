from __future__ import annotations

import argparse
import asyncio
import json

from asr_agent.orchestrator import AsrAgentOrchestrator
from asr_agent.paths import default_workspace_path


def _print_part(_event_type: str, data: dict) -> None:
    part = data.get("part") or {}
    ptype = part.get("type")
    role = part.get("role")
    if ptype == "text" and role == "assistant":
        text = (part.get("text") or "").strip()
        if text:
            print(f"\n🤖 {text}")
    elif ptype == "text" and role == "user":
        print(f"\n🧑 {part.get('text', '').strip()}")
    elif ptype == "tool_call":
        print(f"\n🔧 [{part.get('name')}] {part.get('intend', '')}")
        if part.get("input"):
            print(f"   args: {json.dumps(part['input'], ensure_ascii=False)}")
    elif ptype == "tool_result":
        rt = (part.get("resultText") or part.get("text") or "").strip()
        if rt:
            print(f"   ↳ {rt[:600]}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="asr-agent")
    sub = parser.add_subparsers(dest="command", required=True)
    p_send = sub.add_parser("send", help="给 agent 发一条消息并打印整轮过程")
    p_send.add_argument("text")
    sub.add_parser("stats", help="打印当前词库统计")
    sub.add_parser("llm-config", help="打印生效的 LLM 配置(已脱敏)")
    args = parser.parse_args()

    workspace = default_workspace_path()
    orch = AsrAgentOrchestrator(workspace)
    orch.initialize(reporter=lambda m: print(m, flush=True))

    if args.command == "stats":
        print(json.dumps(orch.get_dictionary_stats(), ensure_ascii=False, indent=2))
        return
    if args.command == "llm-config":
        print(json.dumps(orch.get_llm_config(), ensure_ascii=False, indent=2))
        return
    if args.command == "send":
        orch.set_realtime_event_sink(_print_part)
        asyncio.run(orch.send_main_user_message(args.text))
        print("\n--- 完成 ---")


if __name__ == "__main__":
    main()
