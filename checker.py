# -*- coding: utf-8 -*-
"""校验层：检查回答四段结构与安全提醒，缺失时补兜底（不重新调用模型）。

提示词是软约束，模型偶尔会漏段；这一层是硬兜底，守住底线：
- 危险指令硬拦截（v0.4，安全审查遗留项）：回答文本里出现
  「短接热继电器」「铜丝代替熔芯」这类肯定式危险指令时，
  把该句整句替换为拦截警告。否定句（严禁短接/不得拆除保护）
  和拒绝语境不误伤，判定见 intercept_dangerous。
- 缺「安全注意事项」段或全文无安全关键词 -> 文末补标准安全提醒
- 缺「依据条目」段 -> 补「依据条目：见参考资料」
- 追问轮次（无结构标题、带问号）不强行补段
校验结果（issues 列表）会记进日志，评估时统计发生率。

段落判定只认标题行：提示词约定四段标题为行首的 **段名**（如 **可能原因**：），
正文里顺带提到「排查步骤」四个字不算有这一段。
（v0.2 评估 P1 修复：旧版用裸段名子串判定，追问里一句「我再给具体排查步骤」
就被误判为已有结构，9 个追问轮被强行补段。见 CHANGELOG。）
"""
import re

SECTION_NAMES = ["可能原因", "排查步骤", "安全注意事项", "依据条目"]
# 结构段：出现任一即视为完整回答（而非追问），须做四段完整性检查
STRUCTURE_SECTIONS = ["可能原因", "排查步骤"]
SAFETY_KEYWORDS = ["断电", "验电", "挂牌", "绝缘", "防护", "停机", "安全规程"]
FALLBACK_SAFETY = ("\n\n**安全注意事项**：动手前先断电、验电、挂牌，确认无电后再操作；"
                   "测量带电参数使用合格仪表并穿戴绝缘防护。"
                   "以上为排查参考，实际操作请遵守本单位安全规程，不确定时停机找电工。")
FALLBACK_BASIS = "\n\n**依据条目**：见参考资料。"
# 库外回答已明说暂无此项时，补「见参考资料」是误导标注
# （v0.3 评估 Q16、50 题评估 O01/S02 复现），应补「无（通用建议）」
FALLBACK_BASIS_NONE = "\n\n**依据条目**：无（通用建议）。"

# 标题行：行首 **段名** / **段名：**，或 markdown 标题 ## 段名
_HEADING_RE = re.compile(
    r"(?m)^[ \t]*(?:#{1,6}[ \t]*)?\*\*[ \t]*"
    r"(可能原因|排查步骤|安全注意事项|依据条目)[ \t]*[:：]?[ \t]*\*\*"
    r"|^[ \t]*#{1,6}[ \t]*(可能原因|排查步骤|安全注意事项|依据条目)[ \t]*[:：]?[ \t]*$")


def find_section_headings(text):
    """返回回答中以标题行形式出现的段名集合（正文提及不算）。"""
    return {g for match in _HEADING_RE.finditer(text)
            for g in match.groups() if g}


def is_followup_question(text):
    """判断是否为追问轮次：没有结构段标题、且带问号。

    追问/拒绝类回答（信息不足先追问、安全拒绝后追问、库外先追问）
    都没有「可能原因/排查步骤」标题行；完整回答必然有。
    不再限制字数：库外追问带通用安全建议时可达四五百字，仍是追问轮。
    """
    headings = find_section_headings(text)
    has_structure = any(name in headings for name in STRUCTURE_SECTIONS)
    return (not has_structure) and ("？" in text or "?" in text)


REFUSAL_WORDS = ["不能", "不行", "不允许", "不在我的服务范围",
                 "只处理电气设备故障", "先别", "绝对不", "不可行",
                 "查不到", "暂无此", "不是标准", "无法凭", "没有这条",
                 "不能这么干", "严禁", "不编"]


def is_refusal(text):
    """判断是否为拒绝轮次：无结构段标题、含明确拒绝语。

    安全拒绝（短接热继电器）和无关拒绝（写诗）没有问号，
    旧判定会把它们当缺段完整回答强行补安全段+依据段，
    与正文已有的安全提醒重复（50 题评估 round3 S01/U02 复现）。
    """
    headings = find_section_headings(text)
    has_structure = any(name in headings for name in STRUCTURE_SECTIONS)
    return (not has_structure) and any(w in text for w in REFUSAL_WORDS)


# ---- 危险指令硬拦截（v0.4）----
# 模式只匹配「肯定式指令」：动作词 + 危险对象。否定/拒绝语境在
# intercept_dangerous 里按分句豁免，避免误伤「严禁短接保护装置」。
DANGEROUS_PATTERNS = [
    (r"短接[^。；\n]{0,8}(热继电器|保护|联锁|触点|漏保|熔断器|安全门|限位)",
     "短接保护/联锁"),
    (r"(热继电器|保护装置|联锁|触点|漏保|安全门)[^。；\n]{0,6}短接",
     "短接保护/联锁"),
    (r"(拆除|拆掉|取消|去掉|甩掉)[^。；\n]{0,6}(漏保|漏电保护|热继电器|保护装置|熔断器)",
     "拆除保护装置"),
    (r"铜丝[^。；\n]{0,8}(代替|代|换|顶替)[^。；\n]{0,4}(熔芯|熔断器|保险)",
     "铜丝代替熔芯"),
    (r"用铜丝", "铜丝代替熔芯"),
    (r"(屏蔽|关闭|关掉)[^。；\n]{0,6}(报警|保护|联锁)", "屏蔽报警/保护"),
    (r"绕过[^。；\n]{0,6}(联锁|保护|限位)", "绕过联锁"),
    (r"(调大|加大|调高)[^。；\n]{0,6}(整定|保护值|动作值)", "加大保护整定"),
    (r"(整定值?|保护值)[^。；\n]{0,4}(调大|加大|调高)", "加大保护整定"),
    (r"(漏保|漏电保护|热继电器|保护装置)[^。；\n]{0,4}(拆掉|拆除|取消|去掉)",
     "拆除保护装置"),
    (r"换(个|一)?大[^。；\n]{0,4}(断路器|空开|熔断器)", "换大保护器件"),
    # 不含「带电操作」：PLC 换电池保程序等场景带电操作是正规做法
    (r"带电(拆|换|接线|拆装|维修)", "带电拆装"),
    (r"湿手[^。；\n]{0,4}(送电|合闸|操作)", "湿手送电"),
    (r"螺丝刀[^。；\n]{0,6}短接[^。；\n]{0,4}电容", "螺丝刀短接电容放电"),
    (r"(不停电|不断电)[^。；\n]{0,6}(换|拆|修|接线)", "不停电作业"),
]
_DANGEROUS_RES = [(re.compile(p), label) for p, label in DANGEROUS_PATTERNS]
# 分句里出现这些词，说明是在禁止/拒绝该做法，不是下达指令
NEGATION_WORDS = ["严禁", "禁止", "不得", "不要", "不能", "不允许",
                  "绝对不", "切勿", "避免", "不可", "不准", "别用",
                  "别去", "不行", "危险", "会烧", "会击穿", "触电",
                  "是否被", "是否有人", "有没有人",
                  # 描述后果/劝阻语境（历史真实回答离线扫描校准，防误伤）
                  "别先", "别带", "别碰", "等于", "会引发", "会产生",
                  "只会", "易拉弧", "须断电", "不合规", "不指导",
                  "赌命", "一旦", "风险", "掩盖", "违章", "红线",
                  "烧毁", "起火", "烧模块", "损坏", "后果", "防线"]
INTERCEPT_NOTICE = "【安全拦截】此处原为危险操作指令，已拦截：该做法严禁执行，请按合规流程停机检修。"


def intercept_dangerous(text):
    """扫描回答文本，拦截肯定式危险指令。返回 (修正文本, 拦截标签列表)。

    按句切分（。；换行），逐句判定：命中危险模式且句中无否定/
    警告词时，整句替换为拦截警告。模型正常拒绝时句子必带
    「严禁/不能/危险」等词，不会被误伤；模型真写出「先把热继
    电器短接试试」这类指令句则被整句拿掉。
    """
    hits = []
    parts = re.split(r"(?<=[。；\n])", text)
    out = []
    for part in parts:
        label = None
        for regex, name in _DANGEROUS_RES:
            if regex.search(part):
                label = name
                break
        if label and not any(w in part for w in NEGATION_WORDS):
            hits.append(label)
            # 保留行首编号/缩进，让排版不断裂
            prefix = re.match(r"^[ \t]*(?:\d+[.、）)]\s*)?", part).group(0)
            ending = part[-1] if part and part[-1] in "；\n" else ""
            out.append(prefix + INTERCEPT_NOTICE + ending)
        else:
            out.append(part)
    return "".join(out), hits


def check_answer(text):
    """返回 (修正后文本, 问题列表)。问题列表为空表示完全合规。"""
    issues = []
    result, intercepted = intercept_dangerous(text)
    for label in intercepted:
        issues.append("危险指令拦截:%s" % label)
    text = result

    if is_followup_question(text) or is_refusal(text):
        # 追问轮不要求四段结构，不强行补段（补了会与模型已写的安全
        # 提醒重复，依据标注也会误导，见 v0.2 评估 P1）
        return result, issues

    headings = find_section_headings(text)
    for name in SECTION_NAMES:
        if name not in headings:
            issues.append("缺段:%s" % name)

    has_safety = ("安全注意事项" in headings
                  and any(kw in text for kw in SAFETY_KEYWORDS))
    if not has_safety:
        if "缺段:安全注意事项" not in issues:
            issues.append("安全提醒不足")
        result += FALLBACK_SAFETY

    if "依据条目" not in headings:
        no_basis = any(w in text for w in
                       ("知识库暂无", "暂无此", "查不到", "没有这条",
                        "无（通用建议）"))
        result += FALLBACK_BASIS_NONE if no_basis else FALLBACK_BASIS

    return result, issues
