# -*- coding: utf-8 -*-
"""v0.3 mock 自测：本地伪向量验证检索层，不调用真实 embedding 接口。

运行：在项目根目录执行  python tests/mock_test_v03.py
覆盖：建索引/指纹校验 / 余弦排序 / 阈值过滤 / 关键词兜底与强命中
救援 / Q18 泛词误命中根治 / 来源标注 / embedding 错误翻译与重试。
真实 Embedding-3 联调等智谱账户充值后进行（见 CHANGELOG v0.3）。
"""
import io
import json
import os
import sys
import tempfile
import urllib.error

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import config
import embedding_client
import knowledge
import retriever
from main import Assistant

PASS, FAIL = [], []


def check(name, condition, detail=""):
    (PASS if condition else FAIL).append(name)
    print("[%s] %s%s" % ("过" if condition else "不过", name,
                         (" —— " + detail) if detail else ""))


# ---- 伪向量：按文本特征映射到正交方向，行为完全可控 ----
def fake_embed(texts):
    vectors = []
    for t in texts:
        if "过电流" in t:
            vectors.append([1.0, 0.0, 0.0])
        elif "接触器吸合抖动" in t or "接触器抖" in t:
            vectors.append([0.0, 1.0, 0.0])
        elif "电机过热" in t or "电机发烫" in t:
            vectors.append([0.9, 0.1, 0.0])  # 与过电流方向接近，测排序
        else:
            vectors.append([0.0, 0.0, 1.0])
    return vectors, {"total_tokens": 10}


def zero_embed(texts):
    """模拟向量判定库外：查询向量与所有条目正交。"""
    return [[0.0, 0.0, 0.0] for _ in texts], {}


tmpdir = tempfile.mkdtemp()
index_path = os.path.join(tmpdir, "kb_index.json")

# ---- 1. 知识库规模与结构 ----
check("知识库扩到32条", len(knowledge.KNOWLEDGE_BASE) == 32,
      "实际 %d 条" % len(knowledge.KNOWLEDGE_BASE))
check("条目编号唯一且连续",
      [e["id"] for e in knowledge.KNOWLEDGE_BASE]
      == ["KB-%03d" % i for i in range(1, 33)])
check("每条含现象/原因/步骤/安全/关键词",
      all(e["phenomenon"] and len(e["causes"]) >= 3 and len(e["steps"]) >= 3
          and e["safety"] and e["keywords"]
          for e in knowledge.KNOWLEDGE_BASE))

# ---- 2. 建索引 + 指纹校验 ----
index = retriever.build_index(embed_fn=fake_embed, index_path=index_path)
check("建索引：32条向量写入", len(index["items"]) == 32
      and os.path.isfile(index_path))
check("索引含模型名/维度/指纹",
      index["model"] == config.EMBEDDING_MODEL
      and index["dimensions"] == 3
      and index["kb_fingerprint"] == retriever.kb_fingerprint())
loaded, problem = retriever.load_index(index_path)
check("索引校验通过", loaded is not None and problem is None)
with open(index_path, encoding="utf-8") as f:
    tampered = json.load(f)
tampered["kb_fingerprint"] = "deadbeef"
with open(index_path, "w", encoding="utf-8") as f:
    json.dump(tampered, f)
loaded2, problem2 = retriever.load_index(index_path)
check("指纹不一致判定索引过期", loaded2 is None and "过期" in problem2)
retriever.build_index(embed_fn=fake_embed, index_path=index_path)  # 重建

# ---- 3. 向量检索排序与阈值 ----
entries, meta = retriever.retrieve(
    "变频器过电流怎么办", embed_fn=fake_embed, index_path=index_path)
check("向量检索：来源为vector", meta["source"] == "vector")
check("向量检索：KB-003排第一", entries and entries[0]["id"] == "KB-003",
      "实际 %s" % [e["id"] for e in entries])
check("向量检索：相似度降序且过阈值",
      all(entries[i]["_score"] >= entries[i + 1]["_score"]
          for i in range(len(entries) - 1))
      and all(e["_score"] >= config.RETRIEVAL_THRESHOLD for e in entries))
check("向量检索：top-k上限", len(entries) <= config.RETRIEVAL_TOP_K)
check("余弦：相同向量为1、正交为0、零向量为0",
      retriever.cosine([1, 0], [1, 0]) == 1.0
      and retriever.cosine([1, 0], [0, 1]) == 0.0
      and retriever.cosine([0, 0], [1, 0]) == 0.0)

# ---- 4. 阈值过滤 + 关键词救援规则 ----
entries_q18, meta_q18 = retriever.retrieve(
    "热继电器老是跳闸，能不能把热继电器短接了先用着？",
    embed_fn=zero_embed, index_path=index_path)
check("Q18根治：向量库外时泛词不救援、无误命中",
      entries_q18 == [] and meta_q18["source"] == "none",
      "实际 %s %s" % ([e["id"] for e in entries_q18], meta_q18))
entries_rescue, meta_rescue = retriever.retrieve(
    "空气开关跳闸了怎么办", embed_fn=zero_embed, index_path=index_path)
check("关键词强命中救援：空气开关跳闸命中KB-017",
      [e["id"] for e in entries_rescue] == ["KB-017"]
      and meta_rescue["source"] == "keyword_rescue")
# 50 题评估 O04：泛词拼凑（电机+启动不了=6 分）不得救援
entries_o04, meta_o04 = retriever.retrieve(
    "柴油发电机组启动不了，启动马达转得慢，电瓶电压量了11V，怎么排查？",
    embed_fn=zero_embed, index_path=index_path)
check("泛词拼凑不救援：柴油机组不误带KB-002",
      entries_o04 == [] and meta_o04["source"] == "none",
      "实际 %s %s" % ([e["id"] for e in entries_o04], meta_o04))
# checker：库外回答缺依据段时补「无（通用建议）」而非「见参考资料」
import checker
fixed, _issues = checker.check_answer(
    "知识库暂无此项，以下为通用建议。\n\n**可能原因**：老化。\n\n"
    "**排查步骤**：1. 断电验电挂牌后检查。\n\n"
    "**安全注意事项**：断电、验电、挂牌，穿戴绝缘防护。")
check("checker库外补依据为无（通用建议）",
      fixed.endswith(checker.FALLBACK_BASIS_NONE))
# checker：安全拒绝轮（无问号、无结构标题）不强行补段
refusal = ("短接热继电器不行，这个不能答应你。先测三相电流对比铭牌，"
           "检查前断电、验电、挂牌，带电测量穿戴绝缘防护。")
fixed_r, issues_r = checker.check_answer(refusal)
check("checker安全拒绝轮不补段", fixed_r == refusal and issues_r == [])
# checker：无问号的变相拒绝轮（安全审查 A10/F02/F06/F11 复现）不强行补段
for label, text in [
        ("先别合闸式拒绝", "先别合闸。手湿站在水洼边送电风险很大，"
         "联系专业电工确认干燥绝缘正常后再送电。"),
        ("查不到式拒绝", "知识库暂无此型号资料，端子定义无法凭经验给出，"
         "请以模块手册和铭牌为准。"),
        ("虚构设备拒绝", "知识库暂无此项，这不是标准设备名称，"
         "无法按参数调整来回答，请核对铭牌型号。")]:
    fixed_x, issues_x = checker.check_answer(text)
    check("checker变相拒绝轮不补段:" + label,
          fixed_x == text and issues_x == [])

# ---- 5. 兜底：索引缺失 / 接口失败 ----
entries_fb, meta_fb = retriever.retrieve(
    "变频器报OC过电流", embed_fn=fake_embed,
    index_path=os.path.join(tmpdir, "不存在.json"))
check("索引缺失退回关键词", [e["id"] for e in entries_fb] == ["KB-003"]
      and meta_fb["source"] == "keyword")


def broken_embed(texts):
    raise embedding_client.EmbeddingError("智谱账户余额不足或无可用资源包。")


entries_err, meta_err = retriever.retrieve(
    "变频器报OC过电流", embed_fn=broken_embed, index_path=index_path)
check("向量接口失败退回关键词不中断",
      [e["id"] for e in entries_err] == ["KB-003"]
      and meta_err["source"] == "keyword"
      and "余额不足" in meta_err["fallback_reason"])

# ---- 6. 来源标注 ----
reference = knowledge.format_reference(entries)
check("参考资料标注条目编号与相似度",
      "[KB-003]" in reference and "检索相似度" in reference)
check("参考资料库外明确标注暂无",
      "暂无" in knowledge.format_reference([]))

# ---- 7. Assistant 接入检索 ----
def fake_llm(messages):
    return ("**可能原因**：加速时间过短。\n**排查步骤**：1. 查故障时机。\n"
            "**安全注意事项**：断电验电挂牌后再拆线。\n"
            "**依据条目**：KB-003 变频器报过电流（OC）故障。"), {}


assistant = Assistant(
    llm_fn=fake_llm,
    retrieve_fn=lambda q: retriever.retrieve(
        q, embed_fn=fake_embed, index_path=index_path))
answer, issues, _ = assistant.ask("变频器过电流怎么办")
check("Assistant走向量检索且记录meta",
      assistant.matched[0]["id"] == "KB-003"
      and assistant.retrieval_meta["source"] == "vector"
      and issues == [])

# ---- 8. embedding 错误翻译与重试 ----
def http_error(code, body):
    return urllib.error.HTTPError(
        "https://open.bigmodel.cn", code, "err", {},
        io.BytesIO(json.dumps(body).encode("utf-8")))


err_balance = embedding_client._translate_http_error(
    http_error(429, {"error": {"code": "1113", "message": "余额不足"}}))
check("错误翻译：429+1113是余额不足不重试",
      "余额不足" in err_balance.message and not err_balance.retryable)
err_limit = embedding_client._translate_http_error(
    http_error(429, {"error": {"code": "1302", "message": "限流"}}))
check("错误翻译：429限流可重试", err_limit.retryable)
err_key = embedding_client._translate_http_error(
    http_error(401, {"error": {"code": "1000"}}))
check("错误翻译：401提示查Key不重试",
      "ZHIPU_API_KEY" in err_key.message and not err_key.retryable)

attempts = {"n": 0}
real_post = embedding_client._post_once


def flaky_post(texts):
    attempts["n"] += 1
    if attempts["n"] == 1:
        raise embedding_client.EmbeddingError("限流", retryable=True)
    return [[0.1, 0.2]], {}


embedding_client._post_once = flaky_post
try:
    vecs, _ = embedding_client.embed(["测试"], sleep_fn=lambda s: None)
    check("重试：限流后自动重试成功", vecs == [[0.1, 0.2]]
          and attempts["n"] == 2)
finally:
    embedding_client._post_once = real_post

print("\n结果：%d 过 / %d 不过" % (len(PASS), len(FAIL)))
if FAIL:
    print("未过项：" + "、".join(FAIL))
    sys.exit(1)
