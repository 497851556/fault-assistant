# -*- coding: utf-8 -*-
"""网页入口（v0.4）：手机竖屏优先的网页应用后端。

选型：Python 标准库 http.server，零第三方依赖。
理由：负责人 Python 基础弱、v1.0 要部署——零依赖意味着自己电脑
一条命令启动、服务器上不用装包不用配环境，代码全在手里能讲清。
代价：没有 FastAPI 的自动文档/校验/异步，本项目只有 3 个接口、
单人演示量级，用不上；以后真上量再换框架，service.py 服务层
不用改，只换这一层。并发用 ThreadingHTTPServer，每会话一把锁。

接口：
  GET  /              前端单页（static/index.html）
  GET  /api/health    健康检查（索引状态、知识库条数，不调模型）
  POST /api/chat      {"session_id": 可选, "message": "..."}
                      -> {"session_id", "answer", "matched",
                          "retrieval", "rounds", "issues"}
  POST /api/reset     {"session_id": "..."} 新话题，清空该会话上下文

运行：python web_server.py   然后手机/电脑浏览器打开
      http://127.0.0.1:8000 （部署时 WEB_HOST=0.0.0.0）
Key 仍走环境变量/.env：DEEPSEEK_API_KEY 必填，ZHIPU_API_KEY
选填（不填自动退回关键词匹配）。
"""
import json
import os
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import checker
import config
import knowledge
import llm_client
import retriever
from service import Assistant, write_log

STATIC_DIR = os.path.join(config.BASE_DIR, "static")
MAX_MESSAGE_CHARS = 2000
MAX_BODY_BYTES = 64 * 1024          # 请求体上限，防超大包打爆内存
SESSION_TTL_SECONDS = 2 * 60 * 60   # 会话 2 小时不用自动清掉，防内存涨
MAX_SESSIONS = 200                  # 演示量级上限，超了清最旧的


class RateLimiter:
    """内存固定窗口限流（v1.0 公开部署防刷）。

    每 IP 每分钟 / 每天 + 全站每天总上限，参数走环境变量
    （config.RATE_*）。窗口按整分钟/整天切分，重启清零。
    check() 返回 None 表示放行，否则返回 (提示, 建议等待秒数)。
    """

    def __init__(self, per_minute=None, per_day=None, global_per_day=None):
        self.per_minute = (config.RATE_PER_IP_PER_MINUTE
                           if per_minute is None else per_minute)
        self.per_day = (config.RATE_PER_IP_PER_DAY
                        if per_day is None else per_day)
        self.global_per_day = (config.RATE_GLOBAL_PER_DAY
                               if global_per_day is None else global_per_day)
        self._minute = {}   # ip -> (窗口起点分钟, 次数)
        self._day = {}      # ip -> (窗口起点天, 次数)
        self._global = [None, 0]
        self._lock = threading.Lock()

    def check(self, ip, now=None):
        now = time.time() if now is None else now
        minute_key, day_key = int(now // 60), int(now // 86400)
        with self._lock:
            # 顺手清掉过期 IP 记录，防字典无限涨
            if len(self._minute) > 10000:
                self._minute = {k: v for k, v in self._minute.items()
                                if v[0] == minute_key}
                self._day = {k: v for k, v in self._day.items()
                             if v[0] == day_key}
            if self.global_per_day:
                if self._global[0] != day_key:
                    self._global = [day_key, 0]
                if self._global[1] >= self.global_per_day:
                    return ("今天的演示额度用完了，明天再来试吧。",
                            int((day_key + 1) * 86400 - now) + 1)
            if self.per_minute:
                win, count = self._minute.get(ip, (minute_key, 0))
                if win != minute_key:
                    win, count = minute_key, 0
                if count >= self.per_minute:
                    return ("问得太快了，歇一分钟再问吧。",
                            int((minute_key + 1) * 60 - now) + 1)
                self._minute[ip] = (win, count + 1)
            if self.per_day:
                win, count = self._day.get(ip, (day_key, 0))
                if win != day_key:
                    win, count = day_key, 0
                if count >= self.per_day:
                    return ("你今天问得够多了，明天再来吧。",
                            int((day_key + 1) * 86400 - now) + 1)
                self._day[ip] = (win, count + 1)
            if self.global_per_day:
                self._global[1] += 1
        return None


class SessionStore:
    """内存会话表：session_id -> (Assistant, 最后活跃时间, 会话锁)。

    每个浏览器会话一个 Assistant 实例，多轮上下文互不串话。
    同一会话的并发请求串行化（连点发送不会把历史写乱）。
    """

    def __init__(self, assistant_factory=None):
        self.factory = assistant_factory or Assistant
        self._sessions = {}
        self._lock = threading.Lock()

    def get_or_create(self, session_id):
        now = time.time()
        with self._lock:
            self._cleanup(now)
            entry = self._sessions.get(session_id) if session_id else None
            if entry is None:
                session_id = uuid.uuid4().hex
                entry = (self.factory(), now, threading.Lock())
                self._sessions[session_id] = entry
            else:
                entry = (entry[0], now, entry[2])
                self._sessions[session_id] = entry
            return session_id, entry[0], entry[2]

    def reset(self, session_id):
        with self._lock:
            entry = self._sessions.get(session_id) if session_id else None
        if entry is None:
            return False
        with entry[2]:
            entry[0].reset()
        return True

    def _cleanup(self, now):
        expired = [sid for sid, (_a, ts, _l) in self._sessions.items()
                   if now - ts > SESSION_TTL_SECONDS]
        for sid in expired:
            del self._sessions[sid]
        while len(self._sessions) > MAX_SESSIONS:
            oldest = min(self._sessions, key=lambda s: self._sessions[s][1])
            del self._sessions[oldest]


def make_handler(store, rate_limiter=None, chat_semaphore=None):
    limiter = rate_limiter if rate_limiter is not None else RateLimiter()
    semaphore = (chat_semaphore if chat_semaphore is not None
                 else threading.BoundedSemaphore(
                     max(1, config.MAX_CONCURRENT_CHATS)))
    class Handler(BaseHTTPRequestHandler):
        server_version = "FaultAssistant/1.0"
        protocol_version = "HTTP/1.1"

        # ---- 工具 ----
        def _send_json(self, code, payload):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY_BYTES:
                return None
            try:
                return json.loads(self.rfile.read(length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return None

        def log_message(self, fmt, *args):
            sys.stderr.write("[web] %s\n" % (fmt % args))

        # ---- 路由 ----
        def do_GET(self):
            if self.path in ("/", "/index.html"):
                return self._serve_static("index.html", "text/html; charset=utf-8")
            if self.path == "/api/health":
                index, problem = retriever.load_index()
                return self._send_json(200, {
                    "ok": True,
                    "version": "1.0",
                    "knowledge_entries": len(knowledge.KNOWLEDGE_BASE),
                    "vector_index": "ready" if index else "fallback_keyword",
                    # 只报状态不报细节，健康检查不泄露路径/Key 信息
                    "vector_index_note": "ok" if index else "keyword fallback",
                    "llm_key_configured": bool(config.API_KEY),
                })
            return self._send_json(404, {"error": "页面不存在"})

        def _serve_static(self, name, content_type):
            path = os.path.join(STATIC_DIR, name)
            if not os.path.isfile(path):
                return self._send_json(500, {"error": "前端文件缺失"})
            with open(path, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.path == "/api/chat":
                return self._chat()
            if self.path == "/api/reset":
                payload = self._read_json() or {}
                ok = store.reset(payload.get("session_id"))
                return self._send_json(200, {"ok": ok})
            return self._send_json(404, {"error": "接口不存在"})

        def _client_ip(self):
            if config.TRUST_PROXY:
                forwarded = self.headers.get("X-Forwarded-For") or ""
                if forwarded.strip():
                    return forwarded.split(",")[0].strip()
            return self.client_address[0]

        def _chat(self):
            limited = limiter.check(self._client_ip())
            if limited:
                message, retry_after = limited
                body = json.dumps({"error": message},
                                  ensure_ascii=False).encode("utf-8")
                self.send_response(429)
                self.send_header("Content-Type",
                                 "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Retry-After", str(retry_after))
                self.end_headers()
                self.wfile.write(body)
                return
            payload = self._read_json()
            if payload is None:
                return self._send_json(400, {"error": "请求格式不对，请刷新页面重试。"})
            message = str(payload.get("message") or "").strip()
            if not message:
                return self._send_json(400, {"error": "请先描述故障现象，例如：变频器报 OC。"})
            if len(message) > MAX_MESSAGE_CHARS:
                return self._send_json(400, {
                    "error": "描述太长了（上限 %d 字），请简明描述现象和报警代码。"
                             % MAX_MESSAGE_CHARS})

            session_id, assistant, session_lock = store.get_or_create(
                payload.get("session_id"))
            if not semaphore.acquire(blocking=False):
                return self._send_json(429, {
                    "error": "同时提问的人有点多，等几秒再发吧。"})
            try:
                return self._chat_locked(session_id, assistant, session_lock,
                                         message)
            finally:
                semaphore.release()

        def _chat_locked(self, session_id, assistant, session_lock, message):
            with session_lock:
                try:
                    answer, issues, usage = assistant.ask(message)
                except llm_client.LLMError as e:
                    write_log({"ok": False, "error": e.message,
                               "channel": "web"})
                    return self._send_json(502, {
                        "session_id": session_id, "error": e.message})
                meta = assistant.meta()
            write_log({"ok": True, "usage": usage, "checker_issues": issues,
                       "channel": "web",
                       "matched": [m["id"] for m in meta["matched"]],
                       "retrieval": meta["retrieval"]})
            return self._send_json(200, {
                "session_id": session_id,
                "answer": answer,
                "issues": issues,
                "matched": meta["matched"],
                "retrieval_source": meta["retrieval"].get("source", ""),
                "rounds": meta["rounds"],
                "is_followup": checker.is_followup_question(answer),
                "is_refusal": checker.is_refusal(answer),
            })

    return Handler


def create_server(host=None, port=None, assistant_factory=None,
                  rate_limiter=None, chat_semaphore=None):
    """建服务器（不启动）。测试用 port=0 随机端口 + 注入假 Assistant。"""
    store = SessionStore(assistant_factory=assistant_factory)
    return ThreadingHTTPServer(
        (host if host is not None else config.WEB_HOST,
         port if port is not None else config.WEB_PORT),
        make_handler(store, rate_limiter=rate_limiter,
                     chat_semaphore=chat_semaphore))


def main():
    key_problem = config.check_api_key()
    if key_problem:
        print(key_problem)
        return 1
    server = create_server()
    host, port = server.server_address[:2]
    print("电气设备故障问答助手 v0.4 网页版已启动：http://%s:%d" % (host, port))
    print("手机演示：同一 Wi-Fi 下把 WEB_HOST 设为 0.0.0.0 后重启，"
          "用电脑局域网 IP 访问。Ctrl+C 停止。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
