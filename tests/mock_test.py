# -*- coding: utf-8 -*-
"""mock 自测：不用真 API Key，用假的模型返回验证 v0.2 全部逻辑。

运行：在项目根目录执行  python tests/mock_test.py
覆盖：知识匹配 / 追问逻辑 / 四段校验 / 安全兜底 / new 切换 /
历史截断 / 错误翻译 / 重试策略 / 失败不丢上下文。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import checker
import knowledge
import llm_client
from main import Assistant

PASS, FAIL = [], []


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print("[%s] %s%s" % ("过" if condition else "不过", name,
                         (" —— " + detail) if detail else ""))


FULL_ANSWER = """**可能原因**：加速时间过短或电机绝缘损坏。
**排查步骤**：1. 记录故障时机；2. 断开电机测绝缘电阻。
**安全注意事项**：断电后等放电指示熄灭，验电后再拆线。
**依据条目**：KB-003 变频器报过电流（OC）故障。"""

NO_SAFETY_ANSWER = """**可能原因**：线圈电压过低。
**排查步骤**：1. 测线圈电压；2. 拆检铁芯端面。"""

FOLLOWUP_QUESTION = "先确认一下：OC 报警是启动瞬间报，还是运行中报？最近检修过吗？"


def fake_llm_factory(responses):
    """按顺序返回预设回答的假模型，并记录每次收到的 messages。"""
    calls = []

    def fake(messages):
        calls.append(messages)
        text = responses[min(len(calls) - 1, len(responses) - 1)]
        return text, {"prompt_tokens": 100, "completion_tokens": 50}

    fake.calls = calls
    return fake


# ---- 1. 知识匹配 ----
check("知识匹配：变频器OC命中KB-003",
      [e["id"] for e in knowledge.match_knowledge("变频器报OC过电流")] == ["KB-003"])
check("知识匹配：电机不启动命中KB-002",
      "KB-002" in [e["id"] for e in knowledge.match_knowledge("电机无法启动怎么办")])
check("知识匹配：库外问题无命中",
      knowledge.match_knowledge("伺服驱动器报编码器错误") == [])
check("参考资料：无命中时明确标注暂无",
      "暂无" in knowledge.format_reference([]))

# ---- 2. 追问逻辑 + 上下文 ----
fake = fake_llm_factory([FOLLOWUP_QUESTION, FULL_ANSWER])
assistant = Assistant(llm_fn=fake)
answer1, issues1, _ = assistant.ask("变频器报OC")
check("追问轮：助手先追问不下结论", answer1 == FOLLOWUP_QUESTION and issues1 == [])
check("首轮注入参考资料",
      "KB-003" in fake.calls[0][-1]["content"]
      and fake.calls[0][0]["role"] == "system")
answer2, issues2, _ = assistant.ask("启动瞬间就报，没检修过")
check("第二轮：结合上下文给四段回答", answer2 == FULL_ANSWER and issues2 == [])
check("第二轮历史含首轮问答",
      len(fake.calls[1]) == 4  # system + 首问 + 追问 + 补充
      and "启动瞬间" in fake.calls[1][-1]["content"])
check("知识只首轮注入（第二轮用户消息不重复参考资料）",
      "【参考资料】" not in fake.calls[1][-1]["content"])

# ---- 3. 四段校验 + 安全兜底 ----
checked, issues = checker.check_answer(NO_SAFETY_ANSWER)
check("校验：缺安全段被检出", "缺段:安全注意事项" in issues)
check("校验：自动补安全提醒兜底", "断电、验电、挂牌" in checked)
check("校验：自动补依据条目", "依据条目" in checked)
checked_full, issues_full = checker.check_answer(FULL_ANSWER)
check("校验：合规回答原样通过", checked_full == FULL_ANSWER and issues_full == [])
check("校验：追问轮不强行补段",
      checker.check_answer(FOLLOWUP_QUESTION) == (FOLLOWUP_QUESTION, []))

# ---- 4. new 切换 ----
assistant.reset()
check("new切换：历史清空", assistant.history == [] and not assistant.started)
fake2 = fake_llm_factory([FULL_ANSWER])
assistant.llm_fn = fake2
assistant.ask("接触器抖动异响")
check("new后重新匹配知识",
      [e["id"] for e in assistant.matched] == ["KB-005"])

# ---- 5. 历史截断（>10轮保留最近6轮）----
fake3 = fake_llm_factory([FULL_ANSWER])
assistant3 = Assistant(llm_fn=fake3)
for i in range(12):
    assistant3.ask("第%d问：变频器报OC" % (i + 1))
check("历史截断：12轮后只保留最近6轮（12条）",
      len(assistant3.history) == 12,
      "实际 %d 条" % len(assistant3.history))
check("历史截断：保留的是最近对话",
      "第12问" in assistant3.history[-2]["content"])

# ---- 6. 错误翻译 ----
check("错误翻译：401提示查Key",
      "API Key" in llm_client._translate_http_error(401).message
      and not llm_client._translate_http_error(401).retryable)
check("错误翻译：402提示充值且不重试",
      "余额不足" in llm_client._translate_http_error(402).message
      and not llm_client._translate_http_error(402).retryable)
check("错误翻译：429可重试",
      llm_client._translate_http_error(429).retryable)
check("错误翻译：5xx可重试",
      llm_client._translate_http_error(503).retryable)

# ---- 7. 重试策略 + 失败不丢上下文 ----
attempts = {"n": 0}
real_post = llm_client._post_once


def flaky_post(messages):
    attempts["n"] += 1
    if attempts["n"] == 1:
        raise llm_client.LLMError("请求太频繁被限流，稍等几秒再试。", retryable=True)
    return FULL_ANSWER, {}


llm_client._post_once = flaky_post
try:
    text, _ = llm_client.chat([{"role": "user", "content": "x"}],
                              sleep_fn=lambda s: None)
    check("重试：限流后自动重试成功", text == FULL_ANSWER and attempts["n"] == 2)
finally:
    llm_client._post_once = real_post


def always_fail(messages):
    raise llm_client.LLMError("连不上 DeepSeek 服务器，请检查网络或代理后重试（对话记录已保留）。",
                              retryable=True)


assistant4 = Assistant(llm_fn=fake_llm_factory([FOLLOWUP_QUESTION]))
assistant4.ask("变频器报OC")
history_before = list(assistant4.history)
assistant4.llm_fn = always_fail
try:
    assistant4.ask("启动时报")
    check("失败不丢上下文", False, "应抛 LLMError")
except llm_client.LLMError:
    check("失败不丢上下文", assistant4.history == history_before)

# ---- 8. P1 修复：追问识别改标题行匹配（v0.2 评估回归）----
# 追问正文顺带提到段名（旧版子串判定会误判为已有结构并强行补段）
FOLLOWUP_MENTIONS_SECTIONS = (
    "先补两个信息：是启动瞬间报 OC，还是刚转一下就报？最近动过电缆吗？"
    "你补充后我再给具体排查步骤和安全注意事项。")
check("P1：追问提及段名不误判、不补段",
      checker.check_answer(FOLLOWUP_MENTIONS_SECTIONS)
      == (FOLLOWUP_MENTIONS_SECTIONS, []))
# 长追问（库外题带通用安全建议，超旧版 300 字上限）同样不补段
LONG_FOLLOWUP = ("知识库暂无此项。先确认两个信息：伺服驱动器是什么品牌型号？"
                 "报警代码原文是什么？在确认前不要带电插拔编码器插头，"
                 "涉及打开电柜的操作必须先断电、验电、挂牌，确认无电后再进行；"
                 "确需测量带电参数时使用合格仪表并穿戴绝缘防护。"
                 "偶发报警先记录报警时的工况，比如震动、温度和运行时长，"
                 "便于后续判断。检查插头前先确认设备已停机，编码器电缆不要"
                 "与动力电缆同槽敷设，避免干扰；插头针脚如有弯曲、氧化，"
                 "不要强行插回，先拍照记录并联系厂家确认型号规格。"
                 "更换编码器涉及零位校准，没有专用工具和参数备份时不要"
                 "自行拆卸，以免扩大故障；把报警代码、发生时机和已做检查"
                 "记录下来，厂家支持时能少走弯路。以上为通用安全建议，实际操作请"
                 "遵守本单位安全规程，不确定时停机找电工或联系厂家处理。")
check("P1：长追问（>300字）不补段",
      len(LONG_FOLLOWUP) > 300
      and checker.check_answer(LONG_FOLLOWUP) == (LONG_FOLLOWUP, []))
# 完整回答只有结构标题、缺安全段：仍须补安全兜底（修复不能误伤）
checked_nosafety, issues_nosafety = checker.check_answer(NO_SAFETY_ANSWER)
check("P1：完整回答缺安全段仍补兜底",
      "缺段:安全注意事项" in issues_nosafety
      and "断电、验电、挂牌" in checked_nosafety)

# ---- 9. P2 修复：只取最高分 + 长度加权（v0.2 评估回归）----
check("P2：Q04 电机嗡嗡响不转命中KB-002且不带KB-005",
      [e["id"] for e in knowledge.match_knowledge(
          "电机启动不了，按按钮接触器咔哒一声吸合，电机嗡嗡响就是不转，啥原因？")]
      == ["KB-002"])
check("P2：PLC输出问题只命中KB-001不带KB-004",
      [e["id"] for e in knowledge.match_knowledge(
          "PLC输入指示灯正常，输出指示灯亮，但负载不工作，怎么排查？")]
      == ["KB-001"])
check("P2：同分并列全部返回（不动作/无信号各3分）",
      [e["id"] for e in knowledge.match_knowledge("不动作无信号")]
      == ["KB-001", "KB-004"])

print("\n结果：%d 过 / %d 不过" % (len(PASS), len(FAIL)))
if FAIL:
    print("未过项：" + "、".join(FAIL))
    sys.exit(1)
