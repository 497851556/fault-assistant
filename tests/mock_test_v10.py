# -*- coding: utf-8 -*-
"""v1.0 mock 测试：公开部署限流 + 并发上限（不调真实接口）。

运行：python tests/mock_test_v10.py
"""
import json
import os
import sys
import threading
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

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


print("== RateLimiter 单元 ==")
lim = web_server.RateLimiter(per_minute=3, per_day=5, global_per_day=100)
now = 1_700_000_000.0
results = [lim.check("1.2.3.4", now=now + i) for i in range(4)]
check("每分钟上限内放行", results[:3] == [None, None, None])
check("超每分钟上限拦截", results[3] is not None and "太快" in results[3][0])
check("其他 IP 不受影响", lim.check("5.6.7.8", now=now) is None)
check("下一分钟窗口恢复", lim.check("1.2.3.4", now=now + 61) is None)

lim = web_server.RateLimiter(per_minute=0, per_day=2, global_per_day=0)
lim.check("1.1.1.1", now=now)
lim.check("1.1.1.1", now=now)
blocked = lim.check("1.1.1.1", now=now)
check("超每天上限拦截", blocked is not None and "今天" in blocked[0])

lim = web_server.RateLimiter(per_minute=0, per_day=0, global_per_day=2)
lim.check("1.1.1.1", now=now)
lim.check("2.2.2.2", now=now)
blocked = lim.check("3.3.3.3", now=now)
check("全站每天总上限拦截", blocked is not None and "额度" in blocked[0])

lim = web_server.RateLimiter(per_minute=0, per_day=0, global_per_day=0)
check("参数为 0 表示不限", all(
    lim.check("9.9.9.9", now=now) is None for _ in range(50)))

print("== 网页接口限流集成 ==")


def fake_llm(messages):
    return ("**可能原因**：缺相。\n**排查步骤**：1.断电验电。\n"
            "**安全注意事项**：先断电。\n**依据条目**：KB-002。"), \
        {"total_tokens": 10}


def fake_retrieve(question):
    return ([{"id": "KB-002", "name": "电机无法启动", "_score": 0.8,
              "phenomenon": "嗡嗡响", "causes": ["缺相"], "steps": ["查电源"],
              "safety": "断电", "keywords": ["电机"]}],
            {"source": "vector", "scores": {"KB-002": 0.8}})


def factory():
    return service.Assistant(llm_fn=fake_llm, retrieve_fn=fake_retrieve)


server = web_server.create_server(
    host="127.0.0.1", port=0, assistant_factory=factory,
    rate_limiter=web_server.RateLimiter(per_minute=2, per_day=100,
                                        global_per_day=100))
port = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d" % port


def http(method, path, payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.headers, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode("utf-8")


try:
    code, _h, _b = http("POST", "/api/chat", {"message": "电机嗡嗡响不转"})
    check("限流内第 1 次 200", code == 200)
    code, _h, _b = http("POST", "/api/chat", {"message": "电机嗡嗡响不转"})
    check("限流内第 2 次 200", code == 200)
    code, headers, body = http("POST", "/api/chat",
                               {"message": "电机嗡嗡响不转"})
    check("超限返回 429", code == 429, "code=%s" % code)
    check("429 带人话提示", "太快" in json.loads(body)["error"])
    check("429 带 Retry-After", headers.get("Retry-After") is not None)
    code, _h, body = http("GET", "/api/health")
    health = json.loads(body)
    check("health 不受限流影响", code == 200 and health["ok"])
    check("health 不泄露 Key", "sk-" not in body
          and health["llm_key_configured"] in (True, False))
finally:
    server.shutdown()
    server.server_close()

print("\n结果：%d 过 / %d 不过" % (passed, failed))
sys.exit(1 if failed else 0)
