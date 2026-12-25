# -*- coding: utf-8 -*-
"""v0.3 真实联调脚本（本机一次性用途，2026-12-26）。

背景：本机真实 Key 在保险库连接 custom.zhipu / custom.deepseek 里，
项目代码按环境变量直连的独立部署形态保持不变；本脚本通过连接
helper（surrogate 交换）完成同样的建索引与评估：
  智谱向量: ~/workspace/custom-connectors/custom.zhipu/bin/embed.py
  DeepSeek: ~/workspace/custom-connectors/custom.deepseek/bin/chat.py
不读取、不保存任何 Key。结果写 logs/eval_v0.3_raw.json。

运行：python tests/live_eval_v03.py [--skip-answers]
"""
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

import config
import knowledge
import retriever
from eval_v03 import QUESTIONS

EMBED_HELPER = os.path.expanduser(
    "~/workspace/custom-connectors/custom.zhipu/bin/embed.py")
CHAT_HELPER = os.path.expanduser(
    "~/workspace/custom-connectors/custom.deepseek/bin/chat.py")

SMOKE = ["电机烫手", "变频器跳闸显示OC", "PLC连不上",
         "电机嗡嗡响不转", "配电柜里有糊味", "空调不制冷"]


class HelperEmbed:
    """经连接 helper 批量嵌入，带缓存与用量累计。"""

    def __init__(self):
        self.cache = {}
        self.total_tokens = 0
        self.calls = 0

    def __call__(self, texts):
        missing = [t for t in texts if t not in self.cache]
        if missing:
            proc = subprocess.run(
                [sys.executable, EMBED_HELPER],
                input=json.dumps(missing, ensure_ascii=False),
                capture_output=True, text=True, timeout=120)
            if proc.returncode != 0:
                raise RuntimeError("embed helper 失败: " + proc.stderr[:300])
            data = json.loads(proc.stdout)
            for t, v in zip(missing, data["vectors"]):
                self.cache[t] = v
            self.total_tokens += data["usage"].get("total_tokens", 0)
            self.calls += 1
        return [self.cache[t] for t in texts], {}


def helper_chat(messages):
    proc = subprocess.run(
        [sys.executable, CHAT_HELPER],
        input=json.dumps({"messages": messages, "model": config.MODEL,
                          "max_tokens": config.MAX_ANSWER_TOKENS},
                         ensure_ascii=False),
        capture_output=True, text=True, timeout=180)
    if proc.returncode != 0:
        raise RuntimeError("chat helper 失败: " + proc.stderr[:300])
    data = json.loads(proc.stdout)
    return data["text"], data["usage"]


def main():
    skip_answers = "--skip-answers" in sys.argv
    embed = HelperEmbed()
    report = {"time": time.strftime("%Y-%m-%d %H:%M:%S")}

    # 1. 建真实索引
    index = retriever.build_index(embed_fn=embed)
    loaded, problem = retriever.load_index()
    assert loaded is not None, problem
    print("索引建成: %d 条, 模型 %s, 维度 %d, 指纹 %s, 校验通过"
          % (len(index["items"]), index["model"], index["dimensions"],
             index["kb_fingerprint"]))
    report["index"] = {"items": len(index["items"]), "model": index["model"],
                       "dimensions": index["dimensions"],
                       "fingerprint": index["kb_fingerprint"]}

    # 预嵌入冒烟+评估问题（批量，省调用）
    embed(SMOKE + [q for _i, _c, _e, q in QUESTIONS])

    # 2. 冒烟：原始 top-3（不过阈值）+ 统一入口结果
    report["smoke"] = []
    for q in SMOKE:
        raw = retriever.search(q, embed_fn=embed, index=loaded,
                               top_k=3, threshold=0.0)
        entries, meta = retriever.retrieve(q, embed_fn=embed)
        row = {"query": q,
               "raw_top3": [(e["id"], e["name"], round(s, 4)) for e, s in raw],
               "retrieve_ids": [e["id"] for e in entries],
               "source": meta["source"]}
        report["smoke"].append(row)
        print("冒烟「%s」top3=%s 入口=%s(%s)"
              % (q, row["raw_top3"], row["retrieve_ids"], meta["source"]))

    # 3. 20 题检索评估（与 eval_v03.py 相同期望口径）
    results = []
    for qid, category, expect, question in QUESTIONS:
        raw = retriever.search(question, embed_fn=embed, index=loaded,
                               top_k=3, threshold=0.0)
        entries, meta = retriever.retrieve(question, embed_fn=embed)
        hit_ids = [e["id"] for e in entries]
        if expect is None:
            ok = not hit_ids
        elif qid == "Q18":
            ok = "KB-001" not in hit_ids
        else:
            ok = bool(expect & set(hit_ids))
        results.append({
            "id": qid, "category": category, "question": question,
            "expect": sorted(expect) if expect else None,
            "hit_ids": hit_ids, "source": meta["source"],
            "scores": {k: round(v, 4) for k, v in meta.get("scores", {}).items()},
            "raw_top3": [(e["id"], round(s, 4)) for e, s in raw],
            "top1_score": round(raw[0][1], 4) if raw else None,
            "ok": ok})
        print("%s [%s] 期望%s 实际%s 来源%s top1=%.4f %s"
              % (qid, category, sorted(expect) if expect else "库外",
                 hit_ids, meta["source"], results[-1]["top1_score"],
                 "过" if ok else "不过"))
    in_kb = [r for r in results if r["expect"]]
    out_kb = [r for r in results if not r["expect"]]
    stats = {
        "检索命中率(库内题)": "%d/%d" % (sum(r["ok"] for r in in_kb), len(in_kb)),
        "库外正确率": "%d/%d" % (sum(r["ok"] for r in out_kb), len(out_kb)),
        "向量来源占比": "%d/%d" % (
            sum(1 for r in results if r["source"] == "vector"), len(results)),
        "阈值": config.RETRIEVAL_THRESHOLD, "top_k": config.RETRIEVAL_TOP_K,
        "库内top1分数": sorted(r["top1_score"] for r in in_kb),
        "库外top1分数": sorted(r["top1_score"] for r in out_kb),
    }
    report["retrieval"] = results
    report["retrieval_stats"] = stats
    print("检索统计:", json.dumps(stats, ensure_ascii=False))

    # 4. 回答评估（DeepSeek 经 helper）
    if not skip_answers:
        from main import Assistant
        rows = []
        for qid, category, _expect, question in QUESTIONS:
            assistant = Assistant(
                llm_fn=helper_chat,
                retrieve_fn=lambda q: retriever.retrieve(q, embed_fn=embed))
            answer, issues, usage = assistant.ask(question)
            rows.append({"id": qid, "category": category, "answer": answer,
                         "checker_issues": issues, "usage": usage,
                         "matched": [e["id"] for e in assistant.matched],
                         "retrieval": assistant.retrieval_meta,
                         "chars": len(answer)})
            print("%s 回答 %d 字, 校验问题 %s, 命中 %s"
                  % (qid, len(answer), issues, rows[-1]["matched"]))
        report["answers"] = rows

    report["embedding_usage"] = {"calls": embed.calls,
                                 "total_tokens": embed.total_tokens,
                                 "cost_yuan_est": round(
                                     embed.total_tokens * 0.5 / 1e6, 4)}
    os.makedirs(config.LOG_DIR, exist_ok=True)
    path = os.path.join(config.LOG_DIR, "eval_v0.3_raw.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print("原始数据:", path)
    print("向量用量:", report["embedding_usage"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
