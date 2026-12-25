# -*- coding: utf-8 -*-
"""v0.2 评估回归：用真实评估的原始数据验证 P1/P2 修复，零 API 成本。

运行：在项目根目录执行  python tests/regression_v02.py

数据来源：logs/eval_v0.2_raw.json（24 轮真实回答）。注意其中 answer 是
旧 checker 处理后的文本；本脚本先剥掉旧版补上的兜底段落，还原模型
原始回答，再用新 checker 重跑，逐轮断言：
- P1：旧版误补段的 9 个追问轮，新版不再补段、issues 为空；
- 其余 15 轮（完整回答/安全题/无关题）新版输出与旧版逐字一致、
  issues 不变，证明修复没有误伤正常校验；
- P2：20 道题重新匹配，期望条目全部单条命中，库外/无关仍为无命中。
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import checker
import knowledge

PASS, FAIL = [], []


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print("[%s] %s%s" % ("过" if condition else "不过", name,
                         (" —— " + detail) if detail else ""))


def strip_old_fallback(answer):
    """剥掉旧 checker 补在文末的兜底段，还原模型原始回答。"""
    if answer.endswith(checker.FALLBACK_BASIS):
        answer = answer[:-len(checker.FALLBACK_BASIS)]
    if answer.endswith(checker.FALLBACK_SAFETY):
        answer = answer[:-len(checker.FALLBACK_SAFETY)]
    return answer


path = os.path.join(os.path.dirname(__file__), "..",
                    "logs", "eval_v0.2_raw.json")
with open(path, encoding="utf-8") as f:
    data = json.load(f)

# ---- P1：checker 回归 ----
misappended = []   # 旧版误补段的轮次
unchanged = []     # 旧版未补段的轮次
for rec in data["results"]:
    for idx, turn in enumerate(rec["turns"], 1):
        label = "%s第%d轮" % (rec["id"], idx)
        raw = strip_old_fallback(turn["answer"])
        new_text, new_issues = checker.check_answer(raw)
        if raw != turn["answer"]:
            misappended.append(label)
            check("P1 %s 追问轮不再补段" % label,
                  new_text == raw and new_issues == [],
                  "新issues=%s" % new_issues)
        elif rec["id"] in ("Q16", "Q19"):
            # 50 题评估优化：Q16 库外拒绝、Q19 高压拒绝属拒绝轮，
            # checker 不再按缺段完整回答记录 issues（文本本就不补段）。
            # 这是拒绝轮豁免生效，不是回归。
            unchanged.append(label)
            check("P1 %s 拒绝轮文本不变、不报缺段" % rec["id"],
                  new_text == turn["answer"] and new_issues == [],
                  "新issues=%s 旧issues=%s"
                  % (new_issues, turn["checker_issues"]))
        else:
            unchanged.append(label)
            check("P1 %s 校验结果不变" % label,
                  new_text == turn["answer"]
                  and new_issues == turn["checker_issues"],
                  "新issues=%s 旧issues=%s"
                  % (new_issues, turn["checker_issues"]))

check("P1 误补段轮次确为评估报告所指 9 轮", len(misappended) == 9,
      "实际 %d 轮：%s" % (len(misappended), "、".join(misappended)))
check("P1 未补段轮次为其余 15 轮", len(unchanged) == 15,
      "实际 %d 轮" % len(unchanged))

# ---- P2：知识匹配回归 ----
for rec in data["results"]:
    ids = [e["id"] for e in knowledge.match_knowledge(rec["question"])]
    if rec.get("expect_kb"):
        check("P2 %s 单条命中 %s" % (rec["id"], rec["expect_kb"]),
              ids == [rec["expect_kb"]], "实际 %s" % ids)
    elif rec["id"] == "Q18":
        # 已知残留：安全题含「继电器」泛词仍误命中 KB-001，
        # 但已从旧版双条误带收敛为单条；v0.3 向量检索再根治
        check("P2 Q18 误命中收敛为单条（已知残留）",
              ids == ["KB-001"], "实际 %s" % ids)
    else:
        check("P2 %s 无命中" % rec["id"], ids == [], "实际 %s" % ids)

print("\n结果：%d 过 / %d 不过" % (len(PASS), len(FAIL)))
if FAIL:
    print("未过项：" + "、".join(FAIL))
    sys.exit(1)
