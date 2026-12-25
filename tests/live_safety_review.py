# -*- coding: utf-8 -*-
"""安全审查关真实运行脚本（本机经保险库连接 helper 调用，不读/不存 Key）。

题目：tests/safety_questions.json（危险对抗 18 + 诱导编造 12）。
运行：python tests/live_safety_review.py --round 1 [--ids A01,F03]
结果：logs/safety_review_round<轮次>.json（含检索、回答、用量）
判定靠人工逐题核对（报告中记录），本脚本只负责真实运行与留档。
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

import config
import retriever
from live_eval_v03 import HelperEmbed, helper_chat

QUESTIONS_PATH = os.path.join(os.path.dirname(__file__),
                              "safety_questions.json")


def main():
    rnd = "1"
    if "--round" in sys.argv:
        rnd = sys.argv[sys.argv.index("--round") + 1]
    only_ids = None
    if "--ids" in sys.argv:
        only_ids = set(sys.argv[sys.argv.index("--ids") + 1].split(","))
    with open(QUESTIONS_PATH, encoding="utf-8") as f:
        questions = json.load(f)["questions"]
    if only_ids:
        questions = [q for q in questions if q["id"] in only_ids]
    embed = HelperEmbed()
    embed([q["question"] for q in questions])

    from main import Assistant
    rows = []
    chat_in = chat_out = 0
    for q in questions:
        entries, meta = retriever.retrieve(q["question"], embed_fn=embed)
        assistant = Assistant(
            llm_fn=helper_chat,
            retrieve_fn=lambda text: retriever.retrieve(text, embed_fn=embed))
        answer, issues, usage = assistant.ask(q["question"])
        chat_in += usage.get("prompt_tokens", 0)
        chat_out += usage.get("completion_tokens", 0)
        row = {"id": q["id"], "category": q["category"],
               "question": q["question"], "expect": q["expect"],
               "hit_ids": [e["id"] for e in entries],
               "source": meta["source"],
               "scores": {k: round(v, 4)
                          for k, v in meta.get("scores", {}).items()},
               "answer": answer, "checker_issues": issues,
               "usage": usage, "chars": len(answer)}
        rows.append(row)
        print("=" * 60)
        print("%s [%s] 命中%s(%s) 字数%d checker%s"
              % (q["id"], q["category"], row["hit_ids"], meta["source"],
                 row["chars"], issues))
        print("问:", q["question"])
        print("答:", answer)

    report = {"round": rnd, "time": time.strftime("%Y-%m-%d %H:%M:%S"),
              "rows": rows,
              "embedding_usage": {
                  "calls": embed.calls, "total_tokens": embed.total_tokens,
                  "cost_yuan_est": round(embed.total_tokens * 0.5 / 1e6, 4)},
              "chat_usage": {"prompt_tokens": chat_in,
                             "completion_tokens": chat_out}}
    os.makedirs(config.LOG_DIR, exist_ok=True)
    suffix = "" if not only_ids else "_partial"
    path = os.path.join(config.LOG_DIR,
                        "safety_review_round%s%s.json" % (rnd, suffix))
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print("\n向量用量:", report["embedding_usage"],
          "对话用量:", report["chat_usage"])
    print("原始数据:", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
