# -*- coding: utf-8 -*-
"""配置层：从环境变量 / .env 文件读取配置。

API Key 只从环境变量 DEEPSEEK_API_KEY 读取，代码里绝不出现 Key 字符串。
本地开发可以把 Key 写进同目录的 .env 文件（.env 已被 .gitignore 忽略，
永远不会进 Git 仓库）。环境变量的优先级高于 .env 文件。
"""
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_dotenv():
    """极简 .env 解析：每行 KEY=VALUE，# 开头是注释。只用标准库，不装包。"""
    path = os.path.join(BASE_DIR, ".env")
    if not os.path.isfile(path):
        return
    # utf-8-sig：记事本保存的 .env 常带 BOM，不处理第一行 Key 名会多出隐形字符
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip().strip('"').strip("'")
            # 环境变量优先，.env 只补没有的
            if key and key not in os.environ:
                os.environ[key] = value


_load_dotenv()

# ---- DeepSeek 配置（都可通过环境变量覆盖，换平台只改配置不改代码）----
API_KEY = os.environ.get("DEEPSEEK_API_KEY", "").strip()
BASE_URL = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
# flash 档模型名以 DeepSeek 开放平台当前公布为准，如与平台不一致改 .env 里的 DEEPSEEK_MODEL
MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat").strip()
TIMEOUT_SECONDS = int(os.environ.get("DEEPSEEK_TIMEOUT", "30"))

# ---- 智谱 Embedding 配置（v0.3 向量检索，Key 同样只从环境变量/.env 读）----
ZHIPU_API_KEY = os.environ.get("ZHIPU_API_KEY", "").strip()
ZHIPU_BASE_URL = os.environ.get(
    "ZHIPU_BASE_URL", "https://open.bigmodel.cn/api/paas/v4").rstrip("/")
EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "embedding-3").strip()
EMBEDDING_DIMENSIONS = int(os.environ.get("EMBEDDING_DIMENSIONS", "1024"))
EMBEDDING_TIMEOUT_SECONDS = int(os.environ.get("EMBEDDING_TIMEOUT", "30"))

# ---- 检索参数（v0.3）----
INDEX_PATH = os.path.join(BASE_DIR, "data", "kb_index.json")
RETRIEVAL_TOP_K = int(os.environ.get("RETRIEVAL_TOP_K", "3"))
# 相似度阈值：低于此值视为库外。2026-12-26 两次校准：
# 20 题评估取 0.66（库外最高 0.654、库内最低 0.662，间隔仅 0.008）；
# 50 题评估首轮详细题 top1 最低 0.6916、库外题最高 0.6645
# （光伏绝缘题擦线误带进 KB-009），间隔扩到 0.027，取中点 0.68。
RETRIEVAL_THRESHOLD = float(os.environ.get("RETRIEVAL_THRESHOLD", "0.68"))
# 向量无命中时关键词兜底的最低分数：挡住「继电器」这类泛词单命中
# （v0.2 评估 Q18 残留，泛词分数 3），只救具体短语的强命中。
KEYWORD_FALLBACK_MIN_SCORE = 5

# ---- 对话参数（设计稿决策点已拍板）----
MAX_HISTORY_ROUNDS = 6      # 历史保留最近 6 轮
TRUNCATE_AFTER_ROUNDS = 10  # 超过 10 轮触发截断
MAX_ANSWER_TOKENS = 1200    # 约对应 600 字回答上限，给结构留余量

LOG_DIR = os.path.join(BASE_DIR, "logs")

# ---- 网页版（v0.4）/ 部署（v1.0）----
# 默认只绑本机 127.0.0.1（自己电脑演示）；部署到云平台时设
# WEB_HOST=0.0.0.0。端口：云平台惯例 PORT 优先，其次 WEB_PORT，
# 默认 8000。
WEB_HOST = os.environ.get("WEB_HOST", "127.0.0.1").strip()
WEB_PORT = int(os.environ.get("PORT") or os.environ.get("WEB_PORT", "8000"))

# ---- 公开部署限流（v1.0，防刷爆 API 余额）----
# 每 IP 每分钟 / 每天上限 + 全站每天总上限 + 全局并发上限。
# 内存固定窗口实现，重启清零，演示量级够用。0 表示不限（本地调试）。
RATE_PER_IP_PER_MINUTE = int(os.environ.get("RATE_PER_IP_PER_MINUTE", "10"))
RATE_PER_IP_PER_DAY = int(os.environ.get("RATE_PER_IP_PER_DAY", "100"))
RATE_GLOBAL_PER_DAY = int(os.environ.get("RATE_GLOBAL_PER_DAY", "500"))
MAX_CONCURRENT_CHATS = int(os.environ.get("MAX_CONCURRENT_CHATS", "4"))
# 部署在平台反向代理后面时，真实访客 IP 在 X-Forwarded-For 里；
# 本地直连不要开（可伪造）。云平台部署设 TRUST_PROXY=1。
TRUST_PROXY = os.environ.get("TRUST_PROXY", "0").strip() == "1"


def check_api_key():
    """启动时检查 Key，缺失时返回人话提示（返回 None 表示正常）。"""
    if not API_KEY:
        return ("未检测到 DEEPSEEK_API_KEY，程序还不能调用大模型。\n"
                "请按 README 的步骤，把 Key 填进本目录的 .env 文件，"
                "或设置系统环境变量 DEEPSEEK_API_KEY 后重新运行。")
    return None
