# -*- coding: utf-8 -*-
"""公共服务层：一次故障排查对话的核心逻辑（v0.4 从 main.py 抽出）。

命令行（main.py）和网页（web_server.py）共用这一层，保证两个入口
的检索、提示词、校验行为完全一致，不复制问答逻辑。

上下文管理（设计稿第 2 节）：每次请求把对话历史整包发给模型；
知识条目只首轮注入；超过 10 轮保留系统提示词 + 最近 6 轮；
失败不丢上下文，用户重试不用重打问题。
"""
import datetime
import json
import os

import checker
import config
import knowledge
import llm_client
import prompt
import retriever


class Assistant:
    """一轮故障排查对话。llm_fn / retrieve_fn 可注入，方便 mock 测试
    和本机联调适配（tests/live_web_v04.py 经保险库 helper 调用）。"""

    def __init__(self, llm_fn=None, retrieve_fn=None):
        self.llm_fn = llm_fn or llm_client.chat
        # v0.3：向量检索为主、关键词兜底（retriever.retrieve 不抛异常）
        self.retrieve_fn = retrieve_fn or retriever.retrieve
        self.reset()

    def reset(self):
        """新话题：清空历史，下一问重新检索知识。"""
        self.history = []          # [{"role":..., "content":...}]，不含系统提示词
        self.matched = []          # 本话题命中的知识条目
        self.retrieval_meta = {}   # 本话题检索来源/相似度（写日志供评估）
        self.started = False       # 是否已问过第一问（知识只首轮注入）
        self.total_rounds = 0      # 本话题累计轮数（截断判断用）

    def _truncate_history(self):
        """累计超过 10 轮后，持续只保留最近 6 轮（决策点 6）。"""
        if self.total_rounds > config.TRUNCATE_AFTER_ROUNDS:
            self.history = self.history[-config.MAX_HISTORY_ROUNDS * 2:]

    def ask(self, question):
        """问一轮，返回 (回答文本, 校验问题列表, usage字典)。

        失败抛 llm_client.LLMError，且不修改对话历史（可直接重试）。
        """
        question = question.strip()
        if not self.started:
            self.matched, self.retrieval_meta = self.retrieve_fn(question)
            reference = knowledge.format_reference(self.matched)
            user_content = prompt.build_first_user_message(question, reference)
        else:
            user_content = question

        messages = ([{"role": "system", "content": prompt.SYSTEM_PROMPT}]
                    + self.history
                    + [{"role": "user", "content": user_content}])

        text, usage = self.llm_fn(messages)  # 失败在此抛错，历史未被污染

        checked_text, issues = checker.check_answer(text)
        self.history.append({"role": "user", "content": user_content})
        self.history.append({"role": "assistant", "content": checked_text})
        self.started = True
        self.total_rounds += 1
        self._truncate_history()
        return checked_text, issues, usage

    def meta(self):
        """本话题的检索元信息（网页端展示依据条目、日志复盘用）。"""
        return {
            "matched": [{"id": e["id"], "name": e["name"],
                         "score": e.get("_score")} for e in self.matched],
            "retrieval": self.retrieval_meta,
            "rounds": self.total_rounds,
        }


def write_log(record):
    """每次调用记一行日志：时间、Token 用量、是否成功、校验结果。"""
    try:
        os.makedirs(config.LOG_DIR, exist_ok=True)
        path = os.path.join(config.LOG_DIR, "calls.log")
        record = dict(record)
        record["time"] = datetime.datetime.now().isoformat(timespec="seconds")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass  # 日志写失败不影响问答
