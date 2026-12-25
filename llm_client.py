# -*- coding: utf-8 -*-
"""模型层：DeepSeek API 调用（OpenAI 兼容格式）、超时/重试、错误翻译成人话。

只用 Python 标准库 urllib，不装第三方包，负责人电脑上开箱可跑。
异常处理严格按设计稿第 5 节：超时/429/5xx/网络错误重试 1 次；
401（Key 错误）/402（余额不足）不重试，直接给人话提示。
"""
import json
import time
import urllib.error
import urllib.request

import config


class LLMError(Exception):
    """给用户看的人话错误。retryable 表示这类失败重试可能有用。"""

    def __init__(self, message, retryable=False):
        super().__init__(message)
        self.message = message
        self.retryable = retryable


def _post_once(messages):
    """发一次请求，返回 (回答文本, usage字典)。失败抛 LLMError。"""
    url = config.BASE_URL + "/chat/completions"
    payload = {
        "model": config.MODEL,
        "messages": messages,
        "max_tokens": config.MAX_ANSWER_TOKENS,
        "stream": False,  # 决策点4：v0.2 不做流式输出
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + config.API_KEY,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=config.TIMEOUT_SECONDS) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        raise _translate_http_error(e.code)
    except TimeoutError:
        raise LLMError("模型响应超时，请检查网络后直接回车重试（对话记录已保留）。",
                       retryable=True)
    except urllib.error.URLError as e:
        # 超时在 urllib 里常以 URLError(reason=timeout) 形式出现
        if isinstance(getattr(e, "reason", None), TimeoutError):
            raise LLMError("模型响应超时，请检查网络后直接回车重试（对话记录已保留）。",
                           retryable=True)
        raise LLMError("连不上 DeepSeek 服务器，请检查网络或代理后重试（对话记录已保留）。",
                       retryable=True)

    try:
        data = json.loads(body)
        text = data["choices"][0]["message"]["content"].strip()
        usage = data.get("usage", {}) or {}
    except (ValueError, KeyError, IndexError, AttributeError):
        raise LLMError("模型返回格式异常，已记录日志；请换个问法或稍后重试。",
                       retryable=True)
    if not text:
        raise LLMError("模型返回为空，已记录日志；请换个问法或稍后重试。",
                       retryable=True)
    return text, usage


def _translate_http_error(code):
    if code == 401:
        return LLMError("API Key 无效或未设置，请按 README 检查 .env 里的 "
                        "DEEPSEEK_API_KEY 是否填对。")
    if code == 402:
        return LLMError("DeepSeek 账户余额不足，请到 platform.deepseek.com "
                        "充值后重试。")
    if code == 429:
        return LLMError("请求太频繁被限流，稍等几秒再试。", retryable=True)
    if 500 <= code < 600:
        return LLMError("DeepSeek 服务暂时不可用，稍后再试（对话记录已保留）。",
                        retryable=True)
    return LLMError("调用模型失败（HTTP %d），请稍后重试。" % code,
                    retryable=True)


def chat(messages, sleep_fn=time.sleep):
    """调用模型，带设计稿规定的重试策略。返回 (回答文本, usage字典)。

    sleep_fn 可注入，方便 mock 测试时不真等 5 秒。
    """
    try:
        return _post_once(messages)
    except LLMError as first_error:
        if not first_error.retryable:
            raise
        # 限流等 5 秒再重试，其余短暂等待 2 秒
        sleep_fn(5 if "限流" in first_error.message else 2)
        return _post_once(messages)  # 第二次失败直接把人话错误抛给上层
