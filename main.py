# -*- coding: utf-8 -*-
"""命令行入口：交互循环、new/quit 命令。问答逻辑在 service.py，
与网页版（web_server.py）共用同一层。

运行：python main.py
命令：直接输入故障描述提问；输入 new 开始新话题；输入 quit 退出。
"""
import sys

import config
import llm_client
from service import Assistant, write_log  # noqa: F401  兼容旧测试 from main import Assistant


def main():
    key_problem = config.check_api_key()
    if key_problem:
        print(key_problem)
        return 1

    assistant = Assistant()
    print("电气设备故障问答助手 v0.4（命令行版，网页版运行 python web_server.py）")
    print("直接描述故障现象提问，例如：变频器报 OC。输入 new 换新话题，quit 退出。\n")

    while True:
        try:
            question = input("你：").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已退出。")
            return 0

        if question.lower() in ("quit", "exit", "q"):
            print("已退出。")
            return 0
        if question.lower() == "new":
            assistant.reset()
            print("已开始新话题，请描述新的故障现象。\n")
            continue
        if not question or all(not ch.isalnum() and ord(ch) < 128
                               for ch in question):
            print("请描述故障现象，例如：变频器报 OC、电机无法启动。\n")
            continue

        print("老师傅思考中……")
        try:
            answer, issues, usage = assistant.ask(question)
        except llm_client.LLMError as e:
            write_log({"ok": False, "error": e.message, "channel": "cli"})
            print("助手：" + e.message + "\n")
            continue

        write_log({"ok": True, "usage": usage, "checker_issues": issues,
                   "channel": "cli",
                   "matched": [e["id"] for e in assistant.matched],
                   "retrieval": assistant.retrieval_meta})
        print("\n助手：" + answer + "\n")


if __name__ == "__main__":
    sys.exit(main())
