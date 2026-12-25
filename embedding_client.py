# -*- coding: utf-8 -*-
"""向量层：智谱 Embedding-3 调用（OpenAI 兼容格式）、超时/重试、错误翻译。

与 llm_client.py 同风格：只用标准库 urllib，Key 从环境变量
ZHIPU_API_KEY 或 .env 读取（config.py），代码里绝不出现 Key 字符串。
重试策略同设计稿：超时/429 限流/5xx/网络错误重试 1 次；
401（Key 错误）/余额不足不重试，直接给人话提示。

注意：智谱余额不足也返回 HTTP 429（错误码 1113），与限流同码不同因，
必须读响应体里的 error.code 区分——余额不足重试多少次都没用。
"""
import json
import time
import urllib.error
import urllib.request

import config


class EmbeddingError(Exception):
    """给用户看的人话错误。retryable 表示这类失败重试可能有用。"""

    def __init__(self, message, retryable=False):
        super().__init__(message)
        self.message = message
        self.retryable = retryable


def _post_once(texts):
    """发一次请求，返回 (向量列表, usage字典)。失败抛 EmbeddingError。"""
    if not config.ZHIPU_API_KEY:
        raise EmbeddingError(
            "未检测到 ZHIPU_API_KEY，向量检索还不能用。"
            "请按 README 把智谱 Key 填进 .env（助手会自动退回关键词匹配）。")
    url = config.ZHIPU_BASE_URL + "/embeddings"
    payload = {
        "model": config.EMBEDDING_MODEL,
        "input": texts,
        "dimensions": config.EMBEDDING_DIMENSIONS,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + config.ZHIPU_API_KEY,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(
                req, timeout=config.EMBEDDING_TIMEOUT_SECONDS) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        raise _translate_http_error(e)
    except TimeoutError:
        raise EmbeddingError("向量接口响应超时，请检查网络后重试。",
                             retryable=True)
    except urllib.error.URLError as e:
        if isinstance(getattr(e, "reason", None), TimeoutError):
            raise EmbeddingError("向量接口响应超时，请检查网络后重试。",
                                 retryable=True)
        raise EmbeddingError("连不上智谱服务器，请检查网络或代理后重试。",
                             retryable=True)

    try:
        data = json.loads(body)
        items = sorted(data["data"], key=lambda d: d["index"])
        vectors = [d["embedding"] for d in items]
        usage = data.get("usage", {}) or {}
    except (ValueError, KeyError, IndexError, AttributeError, TypeError):
        raise EmbeddingError("向量接口返回格式异常，请稍后重试。",
                             retryable=True)
    if len(vectors) != len(texts) or not vectors or not vectors[0]:
        raise EmbeddingError("向量接口返回数量不对，请稍后重试。",
                             retryable=True)
    return vectors, usage


def _translate_http_error(error):
    """HTTP 错误翻译成人话。智谱错误体形如 {"error": {"code": "1113", ...}}。"""
    code = error.code
    detail_code = ""
    try:
        body = json.loads(error.read().decode("utf-8", "replace"))
        detail_code = str(body.get("error", {}).get("code", ""))
    except (ValueError, AttributeError):
        pass
    if code == 401 or detail_code in ("1000", "1001", "1002", "1003", "1004"):
        return EmbeddingError("智谱 API Key 无效或未设置，请按 README 检查 "
                              ".env 里的 ZHIPU_API_KEY 是否填对。")
    if detail_code == "1113" or code == 402:
        return EmbeddingError("智谱账户余额不足或无可用资源包，"
                              "请到 open.bigmodel.cn 控制台充值后重试。")
    if code == 429:
        return EmbeddingError("向量接口请求太频繁被限流，稍等几秒再试。",
                             retryable=True)
    if 500 <= code < 600:
        return EmbeddingError("智谱服务暂时不可用，稍后再试。",
                             retryable=True)
    return EmbeddingError("调用向量接口失败（HTTP %d），请稍后重试。" % code,
                          retryable=True)


def embed(texts, sleep_fn=time.sleep):
    """把一批文本向量化，带重试策略。返回 (向量列表, usage字典)。

    texts 为字符串列表，返回向量与输入同序。sleep_fn 可注入，
    方便 mock 测试时不真等。
    """
    if isinstance(texts, str):
        texts = [texts]
    try:
        return _post_once(texts)
    except EmbeddingError as first_error:
        if not first_error.retryable:
            raise
        sleep_fn(5 if "限流" in first_error.message else 2)
        return _post_once(texts)
