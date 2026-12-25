# -*- coding: utf-8 -*-
"""检索层：知识条目向量索引 + 余弦相似度检索（v0.3 RAG 核心）。

设计决策（面试可讲点）：
- 向量为主、关键词兜底。向量能懂同义说法（「电机嗡嗡响不转」对
  「无法启动」），治 v0.2 泛词抢分与 Q18 误命中；但索引没建、
  知识库改过（指纹不一致）、向量接口失败时，自动退回 v0.2 的
  关键词匹配，保证助手永远能答、永不因检索层崩掉。
- 向量有结果但全部低于相似度阈值时，视为库外；此时只允许
  关键词强命中（分数 >= KEYWORD_FALLBACK_MIN_SCORE，具体短语级）
  救援，泛词单命中不救援——否则 Q18「短接热继电器」又会被
  「继电器」泛词带进无关条目，向量检索就白上了。
- 索引文件 data/kb_index.json 存条目编号+向量+模型名+维度+
  知识库指纹。指纹是条目文本的哈希，知识库一改指纹就变，
  旧索引自动作废走兜底，避免拿旧向量配新条目。
- top-k 默认 3：v0.2 只给 1 条怕带偏，v0.3 条目多了，
  相关条目常有互补（如缺相+过热），给 3 条让模型甄别，
  来源标注会暴露它最终用了哪条，评估可查。

命令行：
  python retriever.py build          建索引（需 ZHIPU_API_KEY）
  python retriever.py check          检查索引状态（不调接口）
  python retriever.py search 问题    试检索一次
"""
import hashlib
import json
import math
import os
import sys

import config
import embedding_client
import knowledge


def entry_text(entry):
    """条目向量化文本：名称+现象+原因+关键词，排查步骤不进向量。

    用户提问描述的是现象，检索要匹配的是「这是什么故障」，
    步骤文本会稀释语义；步骤在命中后整条喂给模型，不丢信息。
    """
    return "。".join([entry["name"], entry["phenomenon"]]
                     + entry["causes"] + entry["keywords"])


def kb_fingerprint(entries=None):
    """知识库指纹：条目编号+向量化文本的哈希，改条目即变。"""
    entries = entries if entries is not None else knowledge.KNOWLEDGE_BASE
    raw = "\n".join(e["id"] + "|" + entry_text(e) for e in entries)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def build_index(embed_fn=None, index_path=None):
    """把全部条目向量化并写索引文件。返回索引 dict。"""
    embed_fn = embed_fn or embedding_client.embed
    index_path = index_path or config.INDEX_PATH
    entries = knowledge.KNOWLEDGE_BASE
    vectors, usage = embed_fn([entry_text(e) for e in entries])
    index = {
        "model": config.EMBEDDING_MODEL,
        "dimensions": len(vectors[0]) if vectors else 0,
        "kb_fingerprint": kb_fingerprint(entries),
        "items": [{"id": e["id"], "vector": v}
                  for e, v in zip(entries, vectors)],
    }
    os.makedirs(os.path.dirname(index_path), exist_ok=True)
    with open(index_path, "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False)
    index["_usage"] = usage
    return index


def load_index(index_path=None):
    """读索引并校验与当前知识库/模型一致。不一致或缺失返回 (None, 原因)。"""
    index_path = index_path or config.INDEX_PATH
    if not os.path.isfile(index_path):
        return None, "索引文件不存在"
    try:
        with open(index_path, encoding="utf-8") as f:
            index = json.load(f)
    except (OSError, ValueError):
        return None, "索引文件损坏"
    if index.get("kb_fingerprint") != kb_fingerprint():
        return None, "知识库已更新，索引过期"
    if index.get("model") != config.EMBEDDING_MODEL:
        return None, "索引模型与当前配置不一致"
    ids = {e["id"] for e in knowledge.KNOWLEDGE_BASE}
    if {item.get("id") for item in index.get("items", [])} != ids:
        return None, "索引条目与知识库不一致"
    return index, None


def cosine(a, b):
    """余弦相似度。零向量或维度不一致返回 0。"""
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def search(question, embed_fn=None, index=None, top_k=None, threshold=None):
    """向量检索：返回 [(条目副本含 _score, 相似度)]，已过阈值、按分降序。"""
    embed_fn = embed_fn or embedding_client.embed
    top_k = top_k if top_k is not None else config.RETRIEVAL_TOP_K
    threshold = (threshold if threshold is not None
                 else config.RETRIEVAL_THRESHOLD)
    by_id = {e["id"]: e for e in knowledge.KNOWLEDGE_BASE}
    vectors, _usage = embed_fn([question])
    query_vec = vectors[0]
    scored = []
    for item in index["items"]:
        score = cosine(query_vec, item["vector"])
        if score >= threshold:
            entry = dict(by_id[item["id"]])
            entry["_score"] = round(score, 4)
            scored.append((entry, score))
    scored.sort(key=lambda pair: (-pair[1], pair[0]["id"]))
    return scored[:top_k]


def _keyword_score(question, entry):
    text = question.lower()
    return sum(len(kw) for kw in entry["keywords"] if kw.lower() in text)


def _keyword_rescue_ok(question, entry):
    """关键词救援资格：总分达标且至少一个具体长短语命中。

    50 题评估 O04「柴油发电机组启动不了」靠「电机」(2)+「启动不了」(4)
    凑出 6 分误救进 KB-002；真正的强命中是「空气开关跳闸」(6)、
    「变频器报OC」(5) 这类单个具体短语。要求单个关键词 >=5 字，
    挡住泛词拼凑，又不误伤具体短语救援。
    """
    text = question.lower()
    hits = [kw for kw in entry["keywords"] if kw.lower() in text]
    return (sum(len(kw) for kw in hits) >= config.KEYWORD_FALLBACK_MIN_SCORE
            and any(len(kw) >= 5 for kw in hits))


def retrieve(question, embed_fn=None, index_path=None):
    """统一检索入口。返回 (条目列表, meta字典)。

    meta.source 取值：vector（向量命中）/ keyword（索引不可用走
    关键词）/ keyword_rescue（向量库外、关键词强命中救援）/
    none（库外）。meta 同时带相似度或兜底原因，写进日志供评估。
    本函数不抛异常：检索层任何失败都退回关键词，保证问答不中断。
    """
    index, problem = load_index(index_path)
    if index is None:
        entries = knowledge.match_knowledge(question)
        return entries, {"source": "keyword" if entries else "none",
                         "fallback_reason": problem}
    try:
        hits = search(question, embed_fn=embed_fn, index=index)
    except Exception as e:  # 接口失败/余额不足等：退回关键词，不中断问答
        entries = knowledge.match_knowledge(question)
        return entries, {"source": "keyword" if entries else "none",
                         "fallback_reason": getattr(e, "message", str(e))}
    if hits:
        return [e for e, _s in hits], {
            "source": "vector",
            "scores": {e["id"]: s for e, s in hits},
        }
    # 向量判定库外：只允许关键词强命中救援，挡泛词误带（Q18 残留）
    rescued = [e for e in knowledge.match_knowledge(question)
               if _keyword_rescue_ok(question, e)]
    if rescued:
        return rescued, {"source": "keyword_rescue",
                         "fallback_reason": "向量低于阈值，关键词强命中"}
    return [], {"source": "none", "fallback_reason": "向量低于阈值"}


def _cli(argv):
    if len(argv) < 2 or argv[1] not in ("build", "check", "search"):
        print(__doc__)
        return 1
    if argv[1] == "check":
        index, problem = load_index()
        if index is None:
            print("索引不可用：%s。运行 python retriever.py build 建索引，"
                  "在此之前助手自动用关键词匹配。" % problem)
            return 1
        print("索引正常：%d 条，模型 %s，维度 %d。"
              % (len(index["items"]), index["model"], index["dimensions"]))
        return 0
    if argv[1] == "build":
        try:
            index = build_index()
        except embedding_client.EmbeddingError as e:
            print("建索引失败：" + e.message)
            return 1
        print("索引已建成：%d 条，模型 %s，维度 %d，写入 %s，用量 %s。"
              % (len(index["items"]), index["model"], index["dimensions"],
                 config.INDEX_PATH, index.get("_usage")))
        return 0
    question = " ".join(argv[2:]).strip()
    if not question:
        print("用法：python retriever.py search 故障描述")
        return 1
    entries, meta = retrieve(question)
    print("检索来源：%s（%s）" % (meta["source"],
                                  meta.get("fallback_reason", "")))
    for e in entries:
        print("  %s %s%s" % (e["id"], e["name"],
                             " 相似度 %.4f" % e["_score"]
                             if "_score" in e else ""))
    if not entries:
        print("  无命中（库外）")
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv))
