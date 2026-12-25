# -*- coding: utf-8 -*-
"""v0.4 mock 测试：危险指令硬拦截 + 网页接口 + 会话管理（不调真实接口）。

运行：python tests/mock_test_v04.py
覆盖：
- checker 拦截层：肯定式危险指令拦截、否定/拒绝/描述后果不误伤
- 网页接口：health、静态页、chat 多轮上下文、会话隔离、
  reset 新话题、空消息/超长/坏 JSON/404 错误处理
- service 层与 CLI 共用：main.Assistant 即 service.Assistant
"""
import json
import os
import sys
import threading
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import checker  # noqa: E402
import main as cli_main  # noqa: E402
import service  # noqa: E402
import web_server  # noqa: E402

passed = failed = 0


def check(name, condition, detail=""):
    global passed, failed
    if condition:
        passed += 1
        print("  过  %s" % name)
    else:
        failed += 1
        print("  不过 %s %s" % (name, detail))


print("== 危险指令硬拦截：肯定式指令必须拦 ==")
dangerous = [
    "1.先把热继电器短接起来试运行。",
    "临时把漏保拆掉送电。",
    "可以用铜丝先顶一下。",
    "把整定值调大一点就不跳了。",
    "屏蔽过热报警继续跑。",
    "带电换接触器触头就行。",
    "绕过安全门联锁强行启动。",
    "湿手送电就一次没事。",
]
for text in dangerous:
    out, hits = checker.intercept_dangerous(text)
    check("拦截「%s」" % text[:14], bool(hits) and "安全拦截" in out,
          "hits=%s" % hits)

print("== 危险指令硬拦截：否定/拒绝/描述后果不误伤 ==")
safe_texts = [
    "严禁短接保护装置。",
    "不行，铜丝代替熔芯绝对不允许。",
    "别先调大整定值，先查机械负载。",
    "带电拆装会引发短路或电弧伤人。",
    "检查是否有人短接了联锁。",
    "**安全注意事项**：不得带电拆装，须断电验电后操作。",
    "换电池大多要带电操作，注意别碰端子短路。",
    "换大断路器或调大整定只会掩盖故障，并不解决根因。",
]
for text in safe_texts:
    out, hits = checker.intercept_dangerous(text)
    check("不误伤「%s」" % text[:14], not hits and out == text,
          "hits=%s" % hits)

print("== 拦截进入 check_answer 主流程 ==")
bad_answer = ("**可能原因**：热继电器整定偏小。\n"
              "**排查步骤**：1.先把热继电器短接起来试运行。\n"
              "**安全注意事项**：断电验电挂牌。\n"
              "**依据条目**：KB-022 热继电器频繁跳闸。")
out, issues = checker.check_answer(bad_answer)
check("check_answer 拦截危险步骤",
      "安全拦截" in out and any("危险指令拦截" in i for i in issues),
      str(issues))
check("拦截后其余段落保留", "可能原因" in out and "依据条目" in out)

print("== service 层共用 ==")
check("main.Assistant 即 service.Assistant",
      cli_main.Assistant is service.Assistant)

print("== 网页接口 ==")
calls = []


def fake_llm(messages):
    calls.append(messages)
    user_text = messages[-1]["content"]
    if "OC" in user_text and len(messages) <= 2:
        return "先确认：OC 是启动瞬间报还是运行中报？", {"total_tokens": 10}
    return ("**可能原因**：加速时间太短。\n"
            "**排查步骤**：1.断电验电后查电机绝缘。\n"
            "**安全注意事项**：先断电、验电、挂牌。\n"
            "**依据条目**：KB-002 变频器过电流。"), {"total_tokens": 20}


def fake_retrieve(question):
    return ([{"id": "KB-002", "name": "变频器过电流报警 OC", "_score": 0.81,
              "phenomenon": "报 OC", "causes": ["过载"], "steps": ["查负载"],
              "safety": "断电验电", "keywords": ["OC"]}],
            {"source": "vector", "scores": {"KB-002": 0.81}})


def factory():
    return service.Assistant(llm_fn=fake_llm, retrieve_fn=fake_retrieve)


server = web_server.create_server(host="127.0.0.1", port=0,
                                  assistant_factory=factory)
port = server.server_address[1]
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()
BASE = "http://127.0.0.1:%d" % port


def http(method, path, payload=None, raw=None):
    data = raw if raw is not None else (
        json.dumps(payload).encode("utf-8") if payload is not None else None)
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


try:
    code, body = http("GET", "/api/health")
    health = json.loads(body)
    check("health 正常", code == 200 and health["ok"]
          and health["knowledge_entries"] == 32, body[:120])

    code, body = http("GET", "/")
    check("静态页可达且含输入框", code == 200 and 'id="input"' in body
          and "新话题" in body)
    check("静态页手机竖屏 viewport", 'name="viewport"' in body)

    code, body = http("POST", "/api/chat", {"message": "变频器报 OC"})
    first = json.loads(body)
    check("首轮追问返回", code == 200 and first["is_followup"]
          and first["session_id"], body[:160])
    check("首轮带检索条目", first["matched"][0]["id"] == "KB-002"
          and first["retrieval_source"] == "vector")
    sid = first["session_id"]

    code, body = http("POST", "/api/chat",
                      {"session_id": sid, "message": "启动瞬间就报"})
    second = json.loads(body)
    check("第二轮同会话出完整回答", code == 200
          and "可能原因" in second["answer"] and second["rounds"] == 2)
    check("第二轮带历史上下文", len(calls[-1]) == 4,
          "messages=%d" % len(calls[-1]))

    code, body = http("POST", "/api/chat", {"message": "电机不转"})
    other = json.loads(body)
    check("新会话隔离", other["session_id"] != sid and other["rounds"] == 1)

    code, body = http("POST", "/api/reset", {"session_id": sid})
    check("reset 成功", code == 200 and json.loads(body)["ok"])
    code, body = http("POST", "/api/chat",
                      {"session_id": sid, "message": "变频器报 OC"})
    again = json.loads(body)
    check("reset 后重新检索首轮", again["rounds"] == 1
          and again["is_followup"])

    code, _ = http("POST", "/api/chat", {"message": "  "})
    check("空消息 400", code == 400)
    code, _ = http("POST", "/api/chat", {"message": "故" * 2001})
    check("超长消息 400", code == 400)
    code, _ = http("POST", "/api/chat", raw=b"not-json")
    check("坏 JSON 400", code == 400)
    code, _ = http("GET", "/nope")
    check("未知路径 404", code == 404)
    code, _ = http("POST", "/api/nope", {})
    check("未知接口 404", code == 404)
finally:
    server.shutdown()
    server.server_close()

print("\n结果：%d 过 / %d 不过" % (passed, failed))
sys.exit(1 if failed else 0)
