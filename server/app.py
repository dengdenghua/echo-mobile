"""
Octopus 账号 + 计费 + 会员 + 大模型中转 —— 服务端骨架(FastAPI + SQLite)。

设计要点:
  - 后台统一持有平台的 **通义千问 API key**(只在服务端,App 永远看不到),
    用户走 /v1/chat/completions 中转 → 按 token 用量扣 **积分**(付费体系,默认路径)。
  - **会员(BYO 解锁)**:购买"会员"商品后当月可在 App 里接自己的大模型(BYO 走客户端直连、
    不经本中转、不扣积分)。本服务只负责"是否会员"这个权益位 + 账号 + 积分。
  - SMS / 支付 / 模型厂商 都做成可插拔的口子:默认 mock(本地可跑通整条链路),
    生产把对应 env 配上即可,App 侧零改动。

只依赖 fastapi(+ uvicorn 运行)+ httpx(中转转发,惰性 import)。SQLite 用标准库,省内存,
适配 1GB 小机。把它放在现有 nginx 后面(反代到 127.0.0.1:8081),App 的 AccountConfig.baseUrl
指向 https://你的域名 即可。
"""
from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import threading
import time
import asyncio
from contextlib import asynccontextmanager, closing
from typing import Any

from ui_html import ADMIN_HTML, REMOTE_CONSOLE_HTML, VOICE_DEMO_HTML  # noqa: F401 — re-exported for routers/tests

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from runtime_backends import RemoteRelayHub, create_rate_limit_backend, enforce_rate_limit
from fastapi.staticfiles import StaticFiles

# ─────────────────────────── 配置(env 可覆盖) ───────────────────────────
DB_PATH = os.environ.get("OCTO_DB", os.path.join(os.path.dirname(__file__), "octo.db"))

# SMS:留空=mock(验证码固定 SMS_MOCK_CODE);生产接阿里云/腾讯云短信时实现 send_sms()
SMS_MOCK_CODE = os.environ.get("SMS_MOCK_CODE", "123456")
SMS_PROVIDER = os.environ.get("SMS_PROVIDER", "mock")  # mock | aliyun | ...

# 仅本地联调放开 mock 验证码(默认关)。否则 mock 固定码会被公网用来无限造号薅免费积分。
# 生产用 EMAIL_PROVIDER=smtp(真实邮件),此开关无影响;本地跑 mock 流程需显式设 ALLOW_MOCK_AUTH=1。
ALLOW_MOCK_AUTH = os.environ.get("ALLOW_MOCK_AUTH", "0").lower() in ("1", "true", "yes")
# 邮箱验证码:mock=固定 EMAIL_MOCK_CODE;生产 EMAIL_PROVIDER=smtp 并配 SMTP_*
EMAIL_PROVIDER = os.environ.get("EMAIL_PROVIDER", "mock")  # mock | smtp
EMAIL_MOCK_CODE = os.environ.get("EMAIL_MOCK_CODE", "123456")
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASS = os.environ.get("SMTP_PASS", "")
SMTP_FROM = os.environ.get("SMTP_FROM", "")

# 支付:mock=下单后查单即视为已支付(本地跑通);生产接微信/支付宝,用 webhook 改单状态
PAYMENT_PROVIDER = os.environ.get("PAYMENT_PROVIDER", "mock")  # mock | stripe | wechat | alipay
if os.environ.get("ENV", "dev") == "production" and PAYMENT_PROVIDER == "mock":
    raise RuntimeError("PAYMENT_PROVIDER=mock is not allowed in production. Configure a real provider (stripe/wechat/alipay) first.")
if PAYMENT_PROVIDER not in {"mock", "stripe", "wechat", "alipay"}:
    raise RuntimeError("PAYMENT_PROVIDER must be one of: mock, stripe, wechat, alipay")
ORDER_RATE_PER_MINUTE = int(os.environ.get("ORDER_RATE_PER_MINUTE", "10"))
PENDING_ORDER_LIMIT = int(os.environ.get("PENDING_ORDER_LIMIT", "5"))
PENDING_ORDER_WINDOW_MS = int(os.environ.get("PENDING_ORDER_WINDOW_MS", str(30 * 60 * 1000)))

# 平台大模型上游(key 只在服务端)。支持多上游:每个模型按 provider 路由到不同 base/key。
# 主上游:通义千问(阿里云百炼,国内北京端点),唯一启用的聊天模型。OpenAI 兼容。
QWEN_API_KEY = os.environ.get("QWEN_API_KEY", "")
QWEN_BASE_URL = os.environ.get("QWEN_BASE_URL", "").rstrip("/")  # OpenAI 兼容 base, 例 https://.../v1
# 备用上游:Agnes(永久免费额度)。OpenAI 兼容。注:Agnes 并发弱,不做文本主力,
# 留作生图/生视频等低频增值用途。
AGNES_API_KEY = os.environ.get("AGNES_API_KEY", "")
AGNES_BASE_URL = os.environ.get("AGNES_BASE_URL", "").rstrip("/")
# 实时语音(Qwen-Omni-Realtime,豆包式实时对话):注意——实时 WS 走**标准 DashScope host**
# (wss://dashscope.aliyuncs.com/api-ws/v1/realtime),不是 compatible-mode base;后者只做 HTTP 聊天。
# key 是账号级的,标准 host 也认。用 QWEN_API_KEY(同一把)。已实测端到端跑通(音频回包 OK)。
VOICE_REALTIME_URL = os.environ.get(
    "VOICE_REALTIME_URL", "wss://dashscope.aliyuncs.com/api-ws/v1/realtime"
).rstrip("/")
# 用 3.5 系:支持 function-calling(工具接管的前提)+ 正常消费 input_text;3.0 不支持工具且忽略文字。
# ⚠️3.5 音色:Ethan/Serena/Dylan/Tina 可真出声,Cherry/Chelsie 会在生成时 400(session.update 假通过)。
VOICE_REALTIME_MODEL = os.environ.get("VOICE_REALTIME_MODEL", "qwen3.5-omni-flash-realtime")
VOICE_REALTIME_VOICE = os.environ.get("VOICE_REALTIME_VOICE", "Serena")
# 3.5 实测能真出声的预设音色(Cherry/Chelsie 生成时 400,已排除)。用户可在这几个里选。
VOICE_PRESET_VOICES = {"Serena", "Ethan", "Dylan", "Tina", "Sunny", "Jada"}
# 声音复刻(Phase 4-B):enrollment 用 qwen-voice-enrollment,target_model 须与合成模型匹配。
VOICE_ENROLL_TARGET = os.environ.get("VOICE_ENROLL_TARGET", "qwen3.5-omni-flash-realtime")
# 允许客户端指定的实时模型白名单(防注入任意 model 名到上游 URL)。缺省回落 VOICE_REALTIME_MODEL。
VOICE_ALLOWED_MODELS = {
    "qwen3-omni-flash-realtime", "qwen3.5-omni-flash-realtime",
    "qwen3-s2s-flash-realtime", "qwen-omni-turbo",
}
# provider 注册:模型 spec 里的 "provider" 决定走哪个上游(base + key)。(mimo 已移除)
PROVIDERS = {
    "qwen": {"base_url": QWEN_BASE_URL, "api_key": QWEN_API_KEY},
    "agnes": {"base_url": AGNES_BASE_URL, "api_key": AGNES_API_KEY},
}
# 默认模型(请求未指定 model 或指定了目录外模型时回退);主力 qwen3.5-flash(阿里百炼)。
DEFAULT_MODEL = os.environ.get("DEFAULT_MODEL", "qwen3.5-flash")
# 运营硬锁:非空时忽略客户端请求的 model,一律用它(防前端/直连 API 切到贵的模型)。
# 解锁恢复多档:清空/删除 .env 里的 FORCE_MODEL 再重启即可。
FORCE_MODEL = os.environ.get("FORCE_MODEL", "").strip()

# 计费:多少积分/1k tokens(输入+输出合计),再乘模型 multiplier。
# 校准(不亏成本):CREDITS_PER_1K_TOKENS ≥ 模型每1k_token的¥成本 ÷ (multiplier × 每积分售价¥)。
# 默认值 0.1 已在 DeepSeek-V4 成本下保持 40%–70% 模型层毛利,同时让用户感知价格接近
# 主流 AI 工具。可通过环境变量微调。
CREDITS_PER_1K_TOKENS = float(os.environ.get("CREDITS_PER_1K_TOKENS", "0.1"))
# 单次输出 token 上限(成本 + 防跑飞双保险)。请求里更大的 max_tokens 会被压到此值;未指定也设成它。
# 思考型模型别设太小(否则正文被 reasoning 吃光),默认 8192。
MAX_OUTPUT_TOKENS = int(os.environ.get("MAX_OUTPUT_TOKENS", "8192"))
# 单次请求允许的最大并行补全数(n)。防止客户端用 n/best_of 让上游按 n× 成本出多份补全,
# 而预扣/扣费只按单份封顶 → 平台上游预算被 n× 放大(经济型 DoS)。best_of 一律丢弃。
MAX_COMPLETIONS = int(os.environ.get("MAX_COMPLETIONS", "4"))
# 生图/生视频(Agnes 增值,key 走 agnes provider):会员/白名单免费,非会员扣固定积分。
# Agnes 对平台免费 → 扣多少都是高毛利。视频 Agnes 全账号限流 1/min,故再加每用户每日配额防独占。
IMAGE_CREDITS = int(os.environ.get("IMAGE_CREDITS", "8"))            # 非会员每张图扣
VIDEO_CREDITS = int(os.environ.get("VIDEO_CREDITS", "40"))           # 非会员每个视频扣(稀缺,贵)
VIDEO_DAILY_QUOTA = int(os.environ.get("VIDEO_DAILY_QUOTA", "3"))    # 每用户每日视频次数上限
IMAGE_MODEL = os.environ.get("IMAGE_MODEL", "agnes-image-2.1-flash")
VIDEO_MODEL = os.environ.get("VIDEO_MODEL", "agnes-video-v2.0")
# ── 盈利模型(后台「盈利/经营」用,均可 env 覆盖):上游成本单价 + 积分售价 ──
QWEN_IN_PRICE = float(os.environ.get("QWEN_IN_PRICE", "0.2"))       # ¥/百万 输入 token(qwen3.5-flash 基础档)
QWEN_OUT_PRICE = float(os.environ.get("QWEN_OUT_PRICE", "2.0"))     # ¥/百万 输出 token
AGNES_IMAGE_COST = float(os.environ.get("AGNES_IMAGE_COST", "0"))   # ¥/张(Agnes 现对平台免费)
AGNES_VIDEO_COST = float(os.environ.get("AGNES_VIDEO_COST", "0"))   # ¥/个
CREDIT_PRICE = float(os.environ.get("CREDIT_PRICE", "0.05"))        # ¥/积分(充值档反推的估算均价)
# 创作者分成比例(用户支付 100 积分 → 创作者得 70,平台得 30)。
# 创作者收益以积分形式发放(不可提现),用于驱动 LLM 再创作,形成数据飞轮。
CREATOR_REVENUE_SHARE = float(os.environ.get("CREATOR_REVENUE_SHARE", "0.7"))
# 灵感广场分类 key(小红书式分类 chips)。recommend=For You=全部,不参与过滤;其余为真过滤维度。
SQUARE_TOPIC_KEYS = ("recommend", "automation", "efficiency", "life", "learning", "device")
# 单帖复刻定价上限(积分);与 plugin_pay 单笔上限对齐,防标天价。
SQUARE_PRICE_MAX = 1000
# ── 广场图文帖图片存储(本地文件, MVP 方案; 后续可平滑迁移 OSS) ──
# 上传根目录:服务端进程工作目录下的 uploads/(生产用 nginx 直接 alias 此目录到 /static/)
UPLOAD_DIR = os.environ.get("UPLOAD_DIR", os.path.join(os.path.dirname(__file__), "uploads"))
# 图片对外暴露的 URL 前缀。客户端用此 + 文件名拼成完整 URL。
# 本地直跑 FastAPI 时用 /static/<file>;生产 nginx alias 时也用 /static/<file> 保持一致。
UPLOAD_URL_PREFIX = os.environ.get("UPLOAD_URL_PREFIX", "/static")
# 单图上限 8MB(图文帖不需要原图,客户端压缩后再传);总计上限 9 张图/帖。
MAX_IMAGE_BYTES = int(os.environ.get("MAX_IMAGE_BYTES", str(8 * 1024 * 1024)))
MAX_IMAGES_PER_POST = int(os.environ.get("MAX_IMAGES_PER_POST", "9"))
# 允许的图片 MIME(白名单,防伪装扩展名)
ALLOWED_IMAGE_MIME = {"image/jpeg", "image/png", "image/webp", "image/gif"}
# 广场发帖限流(每分钟每用户)
SQUARE_POST_RATE_PER_MINUTE = int(os.environ.get("SQUARE_POST_RATE_PER_MINUTE", "5"))
SQUARE_COMMENT_RATE_PER_MINUTE = int(os.environ.get("SQUARE_COMMENT_RATE_PER_MINUTE", "20"))
# 是否仍吃 qwen 免费额度:决定「当前」成本口径(True→当前上游≈0;满负荷口径恒按真实价)
QWEN_FREE_QUOTA = os.environ.get("QWEN_FREE_QUOTA", "1") not in ("0", "false", "False", "")
# 无限额度白名单(管理员/内部账号邮箱):走中转不预扣、不扣费、不被余额拦,仍记 usage_log(credits=0)。
# 逗号分隔、大小写不敏感。
UNLIMITED_EMAILS = {s.strip().lower() for s in os.environ.get("UNLIMITED_EMAILS", "").split(",") if s.strip()}
SIGNUP_BONUS = int(os.environ.get("SIGNUP_BONUS", "100"))
DAILY_BONUS = int(os.environ.get("DAILY_BONUS", "20"))
MEMBERSHIP_DAYS = int(os.environ.get("MEMBERSHIP_DAYS", "30"))
# 会员总天数上限(防 mock 模式或异常重复续费导致会员期无限增长)。默认 365 天。
MEMBER_MAX_DAYS = int(os.environ.get("MEMBER_MAX_DAYS", "365"))
# 内测:每账号累计「免费积分」上限(注册礼+每日领+mock充值+邀请 都算,发满即停;真实付费不受限)
FREE_CAP = int(os.environ.get("FREE_CAP", "3000"))
# 每日免费额度:每个自然日赠送的积分,用完才扣余额。0 表示关闭。
FREE_DAILY_CREDITS = int(os.environ.get("FREE_DAILY_CREDITS", "2"))
# 邀请码(拉新返利):新人填码→新人得 REDEEMER、邀请人得 INVITER;均走免费上限
REFERRAL_REDEEMER_BONUS = int(os.environ.get("REFERRAL_REDEEMER_BONUS", "200"))
REFERRAL_INVITER_BONUS = int(os.environ.get("REFERRAL_INVITER_BONUS", "200"))

# ── 动态定价/运营配置(config_kv 表,运维面板可改、即时生效免重部署)──
# 计费/奖励处用 get_config(key, 默认) 读:DB 有值→按默认类型强转;无值→回落代码默认。
# 只有 PRICING_KEYS 白名单里的 key 允许被 admin 改,防乱写。value 全存字符串。
PRICING_KEYS: dict[str, "tuple[Any, str]"] = {
    "daily_bonus": (DAILY_BONUS, "每日签到赠送积分"),
    "signup_bonus": (SIGNUP_BONUS, "新用户注册礼积分"),
    # 语音实时对话(功能待上线,参数先就位,上线即可面板调):
    "voice_credits_per_min": (5, "语音对话每分钟扣积分"),
    "voice_free_min_member": (10, "会员每日免费语音分钟"),
    "voice_free_min_guest": (1, "非会员每日免费语音分钟"),
    "voice_max_session_min": (30, "单次语音通话上限(分钟)"),
    # 成本核算:
    "cost_snapshot_interval_hours": (6, "成本快照采样间隔(小时)"),
}
_config_cache: "dict[str, tuple[float, str | None]]" = {}
_CONFIG_TTL_S = 30.0


def get_config(key: str, default: Any) -> Any:
    """读运营配置:DB 有值→按 default 类型强转返回;无值/坏值→回落 default。带 30s 进程内缓存。"""
    now = time.time()
    hit = _config_cache.get(key)
    if hit and now - hit[0] < _CONFIG_TTL_S:
        raw = hit[1]
    else:
        with closing(db()) as c:
            row = c.execute("SELECT value FROM config_kv WHERE key=?", (key,)).fetchone()
        raw = row["value"] if row else None
        _config_cache[key] = (now, raw)
    if raw is None or raw == "":
        return default
    try:
        if isinstance(default, bool):
            return raw.strip().lower() in ("1", "true", "yes", "on")
        if isinstance(default, int):
            return int(float(raw))
        if isinstance(default, float):
            return float(raw)
        return raw
    except (ValueError, TypeError):
        return default


def set_config(key: str, value: Any) -> None:
    """写运营配置 + 失效缓存(下次 get_config 重新读)。"""
    with closing(db()) as c:
        c.execute(
            "INSERT INTO config_kv(key, value, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, str(value), now_ms()),
        )
        c.commit()
    _config_cache.pop(key, None)


# 会话:JWT(HS256,无第三方依赖)。生产务必把 JWT_SECRET 换成随机长串。
_jwt_secret_env = os.environ.get("JWT_SECRET", "")
if not _jwt_secret_env:
    if os.environ.get("ENV", "dev") == "production":
        raise RuntimeError("JWT_SECRET must be set in production. Generate one with: python -c \"import secrets; print(secrets.token_urlsafe(48))\"")
    # 未配置且非生产:生成一次性随机密钥(进程级),绝不回退到源码里的公开占位符,
    # 避免误部署(忘了设 ENV=production)时任何人都能用已知 key 离线伪造任意账号 token。
    # 代价:进程重启后旧 token 失效;多 worker 部署务必显式设置 JWT_SECRET。
    _jwt_secret_env = secrets.token_urlsafe(48)
    print("[WARN] JWT_SECRET 未设置,已生成一次性随机密钥(重启后失效)。生产环境请显式配置 JWT_SECRET。", flush=True)
JWT_SECRET = _jwt_secret_env
JWT_EXPIRE_SECONDS = int(os.environ.get("JWT_EXPIRE_SECONDS", str(30 * 24 * 3600)))

# 设备 token HMAC 密钥:与 JWT_SECRET 分离,避免 JWT_SECRET 泄漏时攻击者可同时伪造用户 JWT 和设备 token。
# 未显式配置时回退到 JWT_SECRET 以保持向后兼容(已部署实例升级后旧 deviceToken 仍有效)。
DEVICE_TOKEN_SECRET = os.environ.get("DEVICE_TOKEN_SECRET", "") or JWT_SECRET

# WebSocket Origin 白名单(防 CSWSH)。逗号分隔,如 "https://app.octoapk.com,https://club.octoapk.com"。
# fail-closed:留空时拒绝所有 Origin,避免生产环境误开为允许任意来源。
# 本地开发需测试 WebSocket 时,请显式设置 WS_ALLOWED_ORIGINS=http://localhost:<port>。
WS_ALLOWED_ORIGINS = {
    o.strip().rstrip("/").lower()
    for o in os.environ.get("WS_ALLOWED_ORIGINS", "").split(",")
    if o.strip()
}


def _is_allowed_origin(origin: str) -> bool:
    """检查 WebSocket Origin 是否在白名单中。空白名单时拒绝(fail-closed)。"""
    if not WS_ALLOWED_ORIGINS:
        return False
    return origin.strip().rstrip("/").lower() in WS_ALLOWED_ORIGINS

# 第三方辅助工具下载镜像。生产把 Shizuku 官方 APK 放到 SHIZUKU_APK_PATH 指向的位置;
# 没有配置文件时接口会返回 available=false, App 可提示稍后重试或打开官方文档。
SHIZUKU_APK_PATH = os.environ.get(
    "SHIZUKU_APK_PATH",
    os.path.join(os.path.dirname(__file__), "downloads", "shizuku.apk"),
)
SHIZUKU_VERSION = os.environ.get("SHIZUKU_VERSION", "latest")
SHIZUKU_SOURCE_URL = os.environ.get("SHIZUKU_SOURCE_URL", "https://shizuku.rikka.app/download/")
SHIZUKU_LICENSE_URL = os.environ.get("SHIZUKU_LICENSE_URL", "https://github.com/RikkaApps/Shizuku")

# 管理后台:设了 ADMIN_TOKEN 才开放 /admin/api/*(未设=全部 503,默认安全)。务必用随机长串。
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")
# 管理后台可选 IP 白名单(逗号分隔;空=不限,仅靠 ADMIN_TOKEN)。基于可信来源 IP 校验。
ADMIN_IP_ALLOWLIST = [s.strip() for s in os.environ.get("ADMIN_IP_ALLOWLIST", "").split(",") if s.strip()]
# app 与公网之间的可信反代跳数(nginx=1)。X-Forwarded-For 最左段客户端可伪造,真实客户端 IP
# 取自右数第 TRUSTED_PROXIES 个。设 0 = 无反代,直接用 socket IP(忽略可伪造的 XFF)。
TRUSTED_PROXIES = int(os.environ.get("TRUSTED_PROXIES", "1"))

# 商品目录(kind=membership 的购买会解锁当月 BYO)。priceFen=人民币分;priceUsdCents=美元分
# (英文区显示,约 = 人民币价 ÷ 汇率 × 1.5 的美区溢价,取整到干净价位)。
GOODS = [
    # 月度订阅:credits=永久积分(滚存)、bonusCredits=月度赠送(月底清零)、memberDays=30(解锁 BYO)。
    {"id": "sub_19", "title": "入门月卡", "credits": 1000, "bonusCredits": 500,
     "priceFen": 9900, "priceUsdCents": 1990, "tag": "含自带模型(BYO)", "memberDays": 30, "kind": "subscription"},
    {"id": "sub_29", "title": "划算月卡", "credits": 1500, "bonusCredits": 1500,
     "priceFen": 14900, "priceUsdCents": 2990, "tag": "划算 · 含BYO", "memberDays": 30, "kind": "subscription"},
    {"id": "sub_99", "title": "旗舰月卡", "credits": 5000, "bonusCredits": 7500,
     "priceFen": 49900, "priceUsdCents": 6990, "usdCredits": 3500, "usdBonusCredits": 5000,
     "tag": "超值 · 含BYO", "memberDays": 30, "kind": "subscription"},
]
GOODS_BY_ID = {g["id"]: g for g in GOODS}

# 广场目录(公开下发)。后台改这里即可全量更新，App 无需发版；
# 颜色用 "#RRGGBB"，App 侧解析。与本机强相关的技能/插件不放这里(走 App 本地注册)。
SQUARE_FEED: dict[str, Any] = {
    "posts": [
        {"id": "s1", "title": "让 AI 每天自动整理手机相册，生成回忆视频", "author": "影像助手", "authorInitial": "影",
         "authorColor": "#8B5CF6", "likes": "1.2k", "tag": "自动化", "tagColor": "#6366F1", "coverHeightDp": 180,
         "coverGradient": ["#667EEA", "#764BA2"]},
        {"id": "s2", "title": "3 步搭一个会订外卖的助手", "author": "效率玩家", "authorInitial": "效",
         "authorColor": "#10B981", "likes": "856", "tag": "教程", "tagColor": "#3B82F6", "coverHeightDp": 140,
         "coverGradient": ["#11998E", "#38EF7D"]},
        {"id": "s3", "title": "自动写一周周报，老板直呼专业", "author": "打工侠", "authorInitial": "打",
         "authorColor": "#F59E0B", "likes": "2.3k", "tag": "职场", "tagColor": "#EC4899", "coverHeightDp": 200,
         "coverGradient": ["#FC466B", "#3F5EFB"]},
        {"id": "s4", "title": "自动比价，618 我省了 2000+", "author": "省钱 Bot", "authorInitial": "省",
         "authorColor": "#06B6D4", "likes": "3.1k", "tag": "购物", "tagColor": "#EF4444", "coverHeightDp": 170,
         "coverGradient": ["#00C6FF", "#0072FF"]},
        {"id": "s5", "title": "接入智能家居，一句话控制全屋", "author": "极客居", "authorInitial": "极",
         "authorColor": "#A855F7", "likes": "1.5k", "tag": "IoT", "tagColor": "#8B5CF6", "coverHeightDp": 150,
         "coverGradient": ["#8E2DE2", "#4A00E0"]},
        {"id": "s6", "title": "让助手帮你读论文，10 分钟抓重点", "author": "学术喵", "authorInitial": "学",
         "authorColor": "#EC4899", "likes": "742", "tag": "学习", "tagColor": "#10B981", "coverHeightDp": 145,
         "coverGradient": ["#134E5E", "#71B280"]},
    ]
}

# 灵感发现流(公开下发)。topic 用 key(automation/efficiency/life/learning/device)，App 映射到本地化分类胶囊。
# header/topics 远端化：App 拉到后直接渲染；字段留空时回退到 App 内置本地化资源。
# icon/tint 用 key 字符串与 "#RRGGBB" 颜色，App 端做映射；action: search/universe/publish。
SQUARE_DISCOVERY: dict[str, Any] = {
    "header": {
        "title": "Inspiration Plaza",
        "desc": "Browse ideas, copy templates, and save inspirations you can run right away.",
        "icon": "AutoAwesome",
        "tint": "#5DBCD8",
        "actions": [
            {"icon": "Search", "text": "Search", "action": "search", "tint": "#5DBCD8"},
            {"icon": "Psychology", "text": "My Ghost", "action": "universe", "tint": "#9B8CFF"},
            {"icon": "Add", "text": "Publish", "action": "publish", "tint": "#74A7FF"},
        ],
    },
    "topics": [
        {"key": "recommend", "label": "For You", "tint": "#FF6B6B"},
        {"key": "automation", "label": "Automation", "tint": "#FF9F5A"},
        {"key": "efficiency", "label": "Efficiency", "tint": "#74A7FF"},
        {"key": "life", "label": "Lifestyle", "tint": "#42C893"},
        {"key": "learning", "label": "Learning", "tint": "#9B8CFF"},
        {"key": "device", "label": "Device", "tint": "#5AA0FF"},
    ],
    "posts": [
        {"id": "agent-travel", "title": "Travel Planner: Flights to Itinerary in One Tap",
         "desc": "Enter destination and budget to auto-search attractions, plan routes, and generate a shareable checklist.",
         "author": "Travel Inspiration", "authorInitial": "T", "likes": "3.2k", "topic": "life", "tag": "Lifestyle",
         "tagColor": "#F59E0B", "coverHeight": 168, "cover": ["#FFB199", "#FF0844"], "usage": "18.6k",
         "successRate": "92%", "duration": "About 4 min", "permissions": ["Browser", "Location", "Screenshot"]},
        {"id": "agent-weekly", "title": "Weekly Report Auto-Saver Template",
         "desc": "Pulls chat logs, task lists, and schedules to auto-write a report your boss will love.",
         "author": "Efficiency Player", "authorInitial": "E", "likes": "2.8k", "topic": "efficiency", "tag": "Efficiency",
         "tagColor": "#6366F1", "coverHeight": 138, "cover": ["#667EEA", "#764BA2"], "usage": "12.4k",
         "successRate": "95%", "duration": "About 2 min", "permissions": ["Calendar", "Clipboard", "Documents"]},
        {"id": "agent-phone", "title": "Turn Old Phone into 24/7 Executor",
         "desc": "Let your backup handle messages, screenshots, forwarding, and scheduled tasks while your main phone stays quiet.",
         "author": "Geek Hub", "authorInitial": "G", "likes": "1.7k", "topic": "device", "tag": "Device",
         "tagColor": "#14B8A6", "coverHeight": 190, "cover": ["#134E5E", "#71B280"], "usage": "8.1k",
         "successRate": "89%", "duration": "About 6 min", "permissions": ["Accessibility", "Notifications", "Background"]},
        {"id": "agent-shopping", "title": "Price Tracker Saved Me 2000+",
         "desc": "Monitors historical prices, coupons, and platform promos, and alerts you when the price drops.",
         "author": "Savings Bot", "authorInitial": "S", "likes": "4.6k", "topic": "automation", "tag": "Automation",
         "tagColor": "#EF4444", "coverHeight": 156, "cover": ["#FFD194", "#D1913C"], "usage": "23.9k",
         "successRate": "91%", "duration": "About 3 min", "permissions": ["Browser", "Notifications", "Timer"]},
        {"id": "agent-paper", "title": "Paper Reader: Key Points in 10 Minutes",
         "desc": "Reads PDFs, web pages, and screenshots, auto-extracts conclusions and citable insights.",
         "author": "Academic Assistant", "authorInitial": "A", "likes": "986", "topic": "learning", "tag": "Learning",
         "tagColor": "#A855F7", "coverHeight": 176, "cover": ["#00C6FF", "#0072FF"], "usage": "6.5k",
         "successRate": "94%", "duration": "About 5 min", "permissions": ["Files", "Browser", "Clipboard"]},
        {"id": "agent-voice", "title": "Voice Assistant: Handle Messages While Driving",
         "desc": "Press and speak, auto-detects recipient, adjusts tone, and sends.",
         "author": "Car Enthusiast", "authorInitial": "C", "likes": "742", "topic": "automation", "tag": "Voice",
         "tagColor": "#22C55E", "coverHeight": 146, "cover": ["#F2994A", "#F2C94C"], "usage": "5.7k",
         "successRate": "88%", "duration": "About 2 min", "permissions": ["Microphone", "Notifications", "Accessibility"]},
    ]
}

# 模型目录:现在只有一档(mimo 已移除)= qwen3.5-flash(阿里百炼,原生多模态/便宜),0.5× 扣积分。
# (multiplier 0.2→0.5,2026-06-29:qwen3.5-flash 输出 ¥2/M,0.2 在长输出请求会亏;0.5 保证任何输出占比都不亏。)
# FORCE_MODEL 再兜底硬锁;App 的极速/标准/高级三个 tier 按钮发什么都落到这一档。可用 MODELS_JSON 覆盖。
# (Agnes 并发弱,已退出聊天主力,改作生图/生视频增值用途。)
_DEFAULT_MODELS = [
    {"id": "qwen3.5-flash", "display_name": "极速", "tier": "fast", "multiplier": 0.5,
     "provider": "qwen", "recommended": True},
]
# 模型 id -> 完整 spec(provider/multiplier/...);MODELS_JSON 里没写 provider 的默认归到 qwen。
# 坏配置(非 list / item 缺 id / 解析失败)整体回退默认,不让服务起不来。
try:
    MODELS = json.loads(os.environ["MODELS_JSON"]) if os.environ.get("MODELS_JSON") else _DEFAULT_MODELS
    MODEL_SPEC = {m["id"]: {**m, "provider": m.get("provider", "qwen")}
                  for m in MODELS if isinstance(m, dict) and m.get("id")}
    if not MODEL_SPEC:
        raise ValueError("MODELS_JSON 无有效模型")
except Exception:  # noqa: BLE001 — 配置坏了就回退默认
    MODELS = _DEFAULT_MODELS
    MODEL_SPEC = {m["id"]: {**m, "provider": m.get("provider", "qwen")} for m in MODELS}

_start_time = time.time()
_cost_snapshot_task: "asyncio.Task[None] | None" = None


def _take_cost_snapshot() -> dict[str, Any]:
    """算一次成本/毛利快照(复用 _profit_snapshot 的确定性核算)并存入 cost_snapshots。返回该快照。"""
    snap = _profit_snapshot()
    with closing(db()) as c:
        c.execute(
            "INSERT INTO cost_snapshots(ts, revenue, cost_full, cost_now, credits_spent, "
            "gross_margin_full, cost_per_credit_full, active_users, members, subsidy_full, payload) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                now_ms(), snap.get("revenue", 0), snap.get("costFull", 0), snap.get("costNow", 0),
                snap.get("creditsSpent", 0), snap.get("grossMarginFull") or 0,
                snap.get("costPerCreditFull", 0), snap.get("activeUsers", 0), snap.get("members", 0),
                snap.get("subsidyFull", 0), json.dumps(snap, ensure_ascii=False),
            ),
        )
        c.commit()
    return snap


async def _cost_snapshot_loop() -> None:
    """后台定时:启动先拍一张,之后按 config_kv 的 cost_snapshot_interval_hours 周期拍。"""
    while True:
        try:
            _take_cost_snapshot()
        except Exception:  # noqa: BLE001 — 快照失败静默,不能拖垮服务
            pass
        hours = get_config("cost_snapshot_interval_hours", 6)
        await asyncio.sleep(max(1, int(hours)) * 3600)


@asynccontextmanager
async def _lifespan(application: FastAPI):
    """ASGI lifespan: initialize SQLite schema/upload dir and manage background snapshot task."""
    global _start_time, _cost_snapshot_task
    init_db()
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    _start_time = time.time()
    _cost_snapshot_task = None
    if os.environ.get("ENABLE_COST_SNAPSHOTS", "1") == "1":
        _cost_snapshot_task = asyncio.create_task(_cost_snapshot_loop())
    try:
        yield
    finally:
        if _cost_snapshot_task is not None:
            _cost_snapshot_task.cancel()
            try:
                await _cost_snapshot_task
            except asyncio.CancelledError:
                pass
            _cost_snapshot_task = None


app = FastAPI(title="octopus-account-relay", version="0.3.0", lifespan=_lifespan)

# ─────────────────────────── Middleware ───────────────────────────
from fastapi.middleware.cors import CORSMiddleware

_CORS_ORIGINS = {
    o.strip().rstrip("/").lower()
    for o in os.environ.get("CORS_ORIGINS", "").split(",")
    if o.strip()
}
if _CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(_CORS_ORIGINS),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
        expose_headers=["X-Request-ID"],
        max_age=600,
    )


@app.middleware("http")
async def _security_and_logging(request: Request, call_next: Any) -> Response:
    rid = request.headers.get("x-request-id") or ("r_" + secrets.token_hex(6))
    request.state.rid = rid
    t0 = time.time()
    try:
        response = await call_next(request)
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        print(f"[{rid}] ERR {request.method} {request.url.path} "
              f"({(time.time()-t0)*1000:.0f}ms) -> 500: {type(e).__name__}: {e}", flush=True)
        traceback.print_exc()
        return JSONResponse(
            status_code=500,
            content={"error": {"message": "internal server error", "request_id": rid}},
            headers={"X-Request-ID": rid},
        )
    dur = (time.time() - t0) * 1000
    response.headers["X-Request-ID"] = rid
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["X-XSS-Protection"] = "0"
    if request.url.scheme == "https" or os.environ.get("ENV", "") == "production":
        response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains; preload"
    if 400 <= response.status_code < 500 or response.status_code >= 500 or dur > 1000:
        try:
            ip = client_ip(request)
        except Exception:
            ip = "?"
        print(f"[{rid}] {request.method} {request.url.path} {ip} "
              f"-> {response.status_code} ({dur:.0f}ms)", flush=True)
    return response


# ─────────────────────────── JWT(HS256,stdlib) ───────────────────────────
def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(seg: str) -> bytes:
    return base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4))


def jwt_encode(claims: dict[str, Any], secret: str) -> str:
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64url(json.dumps(claims, separators=(",", ":")).encode())
    signing_input = f"{header}.{body}"
    sig = hmac.new(secret.encode(), signing_input.encode(), hashlib.sha256).digest()
    return f"{signing_input}.{_b64url(sig)}"


def jwt_decode(token: str, secret: str) -> dict[str, Any] | None:
    try:
        header_seg, body_seg, sig_seg = token.split(".")
    except ValueError:
        return None
    signing_input = f"{header_seg}.{body_seg}"
    expected = _b64url(hmac.new(secret.encode(), signing_input.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(expected, sig_seg):
        return None
    try:
        claims = json.loads(_b64url_decode(body_seg))
    except Exception:  # noqa: BLE001
        return None
    if int(claims.get("exp", 0)) < int(time.time()):
        return None
    return claims


# ─────────────────────────── DB ───────────────────────────
def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")  # 并发写等锁至多 5s,避免高并发下 SQLITE_BUSY
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    with closing(db()) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS users(
                user_id TEXT PRIMARY KEY, mobile TEXT UNIQUE, nickname TEXT,
                credits INTEGER NOT NULL DEFAULT 0,
                free_granted INTEGER NOT NULL DEFAULT 0,
                member_expire_at INTEGER NOT NULL DEFAULT 0,
                last_claim_day TEXT DEFAULT '', created_at INTEGER NOT NULL,
                invite_code TEXT, invited_by TEXT,
                daily_free_used INTEGER NOT NULL DEFAULT 0,
                daily_free_date TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS sms_codes(
                mobile TEXT PRIMARY KEY, code TEXT NOT NULL, expire_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS email_codes(
                email TEXT PRIMARY KEY, code TEXT NOT NULL, expire_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS orders(
                order_no TEXT PRIMARY KEY, user_id TEXT NOT NULL, goods_id TEXT NOT NULL,
                amount_fen INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'PENDING',
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS usage_log(
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, model TEXT,
                tokens_in INTEGER, tokens_out INTEGER, credits INTEGER, ts INTEGER
            );
            -- 生图/生视频(Agnes)调用流水:会员也记(免费→credits=0),用于后台按用户统计媒体次数
            CREATE TABLE IF NOT EXISTS media_log(
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, kind TEXT,
                model TEXT, credits INTEGER, ref_id TEXT, ts INTEGER
            );
            -- 意图标签:异步对每段对话首轮消息分类,【只存标签不存任何聊天内容】,用于"用户主要用来做啥"
            CREATE TABLE IF NOT EXISTS message_tags(
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, tag TEXT, model TEXT, ts INTEGER
            );
            CREATE TABLE IF NOT EXISTS admin_log(
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, action TEXT,
                target_user TEXT, detail TEXT
            );
            CREATE TABLE IF NOT EXISTS remote_devices(
                device_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                device_name TEXT NOT NULL, token_hash TEXT NOT NULL,
                created_at INTEGER NOT NULL, last_seen INTEGER NOT NULL,
                revoked INTEGER NOT NULL DEFAULT 0,
                push_token TEXT DEFAULT '', os_version TEXT DEFAULT '',
                app_version TEXT DEFAULT '', device_model TEXT DEFAULT '',
                battery_level INTEGER DEFAULT -1, last_heartbeat_at INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS remote_pair_codes(
                code TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                device_name TEXT NOT NULL DEFAULT '', expires_at INTEGER NOT NULL,
                claimed_device_id TEXT DEFAULT '', created_at INTEGER NOT NULL
            );
            -- 个人网页:公开短链 slug → 某台设备。访客走 /u/<slug>/ 匿名访问,
            -- 请求经设备 WS 中转到手机,手机只回 filesDir/site 里的静态字节(见 /u/ 路由)。
            CREATE TABLE IF NOT EXISTS remote_sites(
                slug TEXT PRIMARY KEY, user_id TEXT NOT NULL, device_id TEXT NOT NULL,
                created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
                disabled INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS credit_transactions(
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
                delta INTEGER NOT NULL, balance_after INTEGER NOT NULL,
                source TEXT NOT NULL, detail TEXT DEFAULT '', ref_id TEXT DEFAULT '',
                ts INTEGER NOT NULL
            );
            -- 幂等键:防同一笔支付被客户端重试/双击重复扣款(见 /plugin/pay)。
            -- (user_id, key) 复合主键:key 由客户端生成(建议 UUID),按用户隔离,重复插入即冲突。
            CREATE TABLE IF NOT EXISTS idempotency_keys(
                user_id TEXT NOT NULL, key TEXT NOT NULL, scope TEXT NOT NULL DEFAULT '',
                ts INTEGER NOT NULL, PRIMARY KEY(user_id, key)
            );
            CREATE TABLE IF NOT EXISTS device_reports(
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
                device_id TEXT NOT NULL, report_type TEXT NOT NULL,
                payload TEXT NOT NULL, ts INTEGER NOT NULL
            );
            -- 插件/技能 registry(开发者上传 → 管理员审核 → 公开)
            CREATE TABLE IF NOT EXISTS registry_assets(
                id TEXT PRIMARY KEY,        -- "<type>/<slug>"
                slug TEXT NOT NULL,
                type TEXT NOT NULL,         -- skill | plugin
                kind TEXT NOT NULL DEFAULT '',  -- browser-script | tool | mini-app | dex | data
                version TEXT DEFAULT '1.0.0',
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                category TEXT DEFAULT '',
                tags TEXT DEFAULT '[]',     -- JSON array of strings
                platforms TEXT DEFAULT '["mobile"]',  -- JSON array
                mode TEXT DEFAULT '',       -- inject | tool | mini-app (hint for client)
                author_id TEXT DEFAULT '',  -- uploader's user_id
                status TEXT DEFAULT 'pending',  -- pending | approved | rejected
                reject_reason TEXT DEFAULT '',
                checksum TEXT DEFAULT '',   -- "sha256:<hex>" of body
                body TEXT DEFAULT '',       -- base64 ZIP (plugin) or markdown text (skill)
                body_size INTEGER DEFAULT 0,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            -- App 崩溃上报(公开无鉴权,崩溃可能发生在登录前/配对前):客户端 uncaught-exception 落盘,
            -- 下次启动后台补传。所有字段均按"客户端上报可能残缺"处理,只在缺整个 body / 超限时拒绝。
            CREATE TABLE IF NOT EXISTS crash_reports(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_model TEXT DEFAULT '',
                manufacturer TEXT DEFAULT '',
                os_version TEXT DEFAULT '',
                sdk_int INTEGER DEFAULT 0,
                app_version TEXT DEFAULT '',
                app_version_code INTEGER DEFAULT 0,
                stack_trace TEXT DEFAULT '',
                thread_name TEXT DEFAULT '',
                available_mem_mb INTEGER DEFAULT 0,
                total_mem_mb INTEGER DEFAULT 0,
                occurred_at INTEGER DEFAULT 0,
                client_ip TEXT DEFAULT '',
                created_at INTEGER NOT NULL
            );
            -- ── 广场图文帖(小红书式) ──
            -- 与 registry_assets(小程序资产)分表:语义/审核流程/权限模型不同,混用会让创作者分成
            -- 与下载计数纠缠。帖子走独立表 + 独立审核队列。
            CREATE TABLE IF NOT EXISTS square_posts(
                id TEXT PRIMARY KEY,             -- "post_<hex>"(不含斜杠:见 square_publish_post 说明)
                author_id TEXT NOT NULL,
                title TEXT NOT NULL,
                content TEXT DEFAULT '',
                cover_url TEXT DEFAULT '',        -- 第一张图 URL(冗余,列表用,避免解 images JSON)
                images TEXT DEFAULT '[]',         -- JSON array of URL strings
                tag TEXT DEFAULT '',
                status TEXT DEFAULT 'pending',    -- pending | approved | rejected
                reject_reason TEXT DEFAULT '',
                moderation_status TEXT DEFAULT '',
                moderation_reason TEXT DEFAULT '',
                likes_count INTEGER NOT NULL DEFAULT 0,
                comments_count INTEGER NOT NULL DEFAULT 0,
                favorites_count INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS square_comments(
                id TEXT PRIMARY KEY,             -- uuid
                post_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                content TEXT NOT NULL,
                parent_id TEXT DEFAULT '',        -- 父评论 id(空=顶级评论);二级回复用
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS square_likes(
                post_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                PRIMARY KEY(post_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS square_follows(
                follower_id TEXT NOT NULL,        -- 关注者
                followee_id TEXT NOT NULL,        -- 被关注者
                created_at INTEGER NOT NULL,
                PRIMARY KEY(follower_id, followee_id)
            );
            CREATE TABLE IF NOT EXISTS square_favorites(
                user_id TEXT NOT NULL,
                post_id TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                PRIMARY KEY(user_id, post_id)
            );
            """
        )
        # 迁移:给已存在的 users 表补 email 列(幂等)
        try:
            c.execute("ALTER TABLE users ADD COLUMN email TEXT")
        except sqlite3.OperationalError:
            pass  # 列已存在
        try:
            c.execute("ALTER TABLE users ADD COLUMN free_granted INTEGER NOT NULL DEFAULT 0")
        except sqlite3.OperationalError:
            pass  # 列已存在
        for _col in ("invite_code TEXT", "invited_by TEXT",
                     "banned INTEGER NOT NULL DEFAULT 0",
                     "daily_free_used INTEGER NOT NULL DEFAULT 0",
                     "daily_free_date TEXT DEFAULT ''",
                     "gift_credits INTEGER NOT NULL DEFAULT 0",  # 赠送积分(月清),与永久 credits 分桶
                     "gift_month TEXT DEFAULT ''",               # 赠送所属月份 YYYYMM;跨月即失效
                     "sub_goods_id TEXT DEFAULT ''",             # 当前订阅档(续费用)
                     "token_version INTEGER NOT NULL DEFAULT 0"):  # 会话代数:登出/封禁时 +1,旧 JWT 即时作废
            try:
                c.execute(f"ALTER TABLE users ADD COLUMN {_col}")
            except sqlite3.OperationalError:
                pass  # 列已存在
        for _col in ("currency TEXT DEFAULT 'CNY'",
                     "amount_minor INTEGER NOT NULL DEFAULT 0"):
            try:
                c.execute(f"ALTER TABLE orders ADD COLUMN {_col}")
            except sqlite3.OperationalError:
                pass  # 列已存在
        for _tbl in ("sms_codes", "email_codes", "remote_pair_codes"):
            try:
                c.execute(f"ALTER TABLE {_tbl} ADD COLUMN failed_attempts INTEGER NOT NULL DEFAULT 0")
            except sqlite3.OperationalError:
                pass
        try:
            c.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email "
                "ON users(email) WHERE email IS NOT NULL AND email != ''"
            )
        except sqlite3.DatabaseError:
            pass
        c.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_invite "
            "ON users(invite_code) WHERE invite_code IS NOT NULL"
        )
        c.execute("CREATE INDEX IF NOT EXISTS idx_remote_devices_user ON remote_devices(user_id, revoked)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_remote_pair_codes_user ON remote_pair_codes(user_id, expires_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_credit_txn_user ON credit_transactions(user_id, ts)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_device_reports_user ON device_reports(user_id, device_id, ts)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_registry_type_status ON registry_assets(type, status, updated_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_crash_reports_created ON crash_reports(created_at)")
        # 广场图文帖索引(列表分页/作者主页/点赞查询)
        c.execute("CREATE INDEX IF NOT EXISTS idx_square_posts_status_created ON square_posts(status, created_at DESC)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_square_posts_author ON square_posts(author_id, created_at DESC)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_square_comments_post ON square_comments(post_id, created_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_square_follows_followee ON square_follows(followee_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_square_favorites_user ON square_favorites(user_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_square_likes_user ON square_likes(user_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_square_follows_follower ON square_follows(follower_id)")
        # 迁移:给 square_posts 补「可复刻应用 + 付费积分 + 分类」列(幂等)。
        # app_ref 空 = 纯图文帖;非空 = 关联一个可运行物,卡片显示「复刻」。
        for _col in (
            "app_ref TEXT DEFAULT ''",                      # 关联可运行物 id(mini-app slug / routine)
            "app_kind TEXT DEFAULT ''",                     # mini-app | routine | skill
            "price_credits INTEGER NOT NULL DEFAULT 0",     # 0=免费复刻,>0=一次性付费积分
            "topic TEXT DEFAULT 'recommend'",               # 分类 key(见 SQUARE_TOPIC_KEYS)
            "sub_price_credits INTEGER NOT NULL DEFAULT 0",  # >0=按月订阅价(月付);与一次性 price_credits 互斥
        ):
            try:
                c.execute(f"ALTER TABLE square_posts ADD COLUMN {_col}")
            except sqlite3.OperationalError:
                pass  # 列已存在
        # 迁移:给 square_posts 补「浏览量 + 溯源」列(幂等)。
        for _col in (
            "views_count INTEGER NOT NULL DEFAULT 0",
            "forked_from TEXT DEFAULT ''",
        ):
            try:
                c.execute(f"ALTER TABLE square_posts ADD COLUMN {_col}")
            except sqlite3.OperationalError:
                pass  # 列已存在
        # 复刻/购买解锁台账:PK(user_id, post_id) 天然幂等,已解锁再下载免费。
        c.execute(
            "CREATE TABLE IF NOT EXISTS square_unlocks("
            "user_id TEXT NOT NULL, post_id TEXT NOT NULL, "
            "paid_credits INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL, "
            "PRIMARY KEY(user_id, post_id))"
        )
        c.execute("CREATE INDEX IF NOT EXISTS idx_square_unlocks_post ON square_unlocks(post_id)")
        # 广场通知台账:点赞/评论/关注/复刻/订阅/fork/回复 等事件通知接收者。
        c.execute(
            "CREATE TABLE IF NOT EXISTS square_notifications("
            "id TEXT PRIMARY KEY, "             # "notif_<hex>"
            "user_id TEXT NOT NULL, "           # 接收者(帖子作者/被关注者/被回复者)
            "actor_id TEXT NOT NULL, "          # 触发者
            "type TEXT NOT NULL, "              # like|comment|follow|acquire|subscribe|fork|reply
            "post_id TEXT DEFAULT '', "         # 关联帖(关注事件无)
            "comment_id TEXT DEFAULT '', "      # 关联评论(回复事件有)
            "read INTEGER NOT NULL DEFAULT 0, " # 0=未读 1=已读
            "created_at INTEGER NOT NULL)"
        )
        c.execute("CREATE INDEX IF NOT EXISTS idx_square_notif_user ON square_notifications(user_id, read, created_at DESC)")
        # 插件按月订阅台账(手动续订):PK(user_id, plugin_ref);plugin_ref = mini-app slug(= square_posts.app_ref)。
        # expire_at 到期即失效(手动续订不自动扣),运行时门控按 plugin_ref 查是否 expire_at>now。
        c.execute(
            "CREATE TABLE IF NOT EXISTS plugin_subscriptions("
            "user_id TEXT NOT NULL, plugin_ref TEXT NOT NULL, post_id TEXT DEFAULT '', "
            "author_id TEXT DEFAULT '', monthly_price INTEGER NOT NULL DEFAULT 0, "
            "expire_at INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL, "
            "last_renew_at INTEGER NOT NULL DEFAULT 0, "
            "PRIMARY KEY(user_id, plugin_ref))"
        )
        c.execute("CREATE INDEX IF NOT EXISTS idx_plugin_subs_expire ON plugin_subscriptions(expire_at)")
        # 动态定价/运营配置:运维面板可改、即时生效免重部署。value 存字符串,读取按默认值类型强转。
        c.execute(
            "CREATE TABLE IF NOT EXISTS config_kv("
            "key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at INTEGER NOT NULL)"
        )
        # 成本/毛利时序快照(后台定时任务写入):给面板画趋势 + 喂 AI 经营顾问自动调价。
        c.execute(
            "CREATE TABLE IF NOT EXISTS cost_snapshots("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, "
            "revenue REAL, cost_full REAL, cost_now REAL, credits_spent INTEGER, "
            "gross_margin_full REAL, cost_per_credit_full REAL, active_users INTEGER, "
            "members INTEGER, subsidy_full REAL, payload TEXT)"
        )
        c.execute("CREATE INDEX IF NOT EXISTS idx_cost_snapshots_ts ON cost_snapshots(ts)")
        # AI 调价建议(提议→人工批准):AI 读成本趋势产建议存这,admin 采纳才写 config_kv。
        c.execute(
            "CREATE TABLE IF NOT EXISTS pricing_proposals("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, config_key TEXT NOT NULL, "
            "current_value TEXT, suggested_value TEXT NOT NULL, reason TEXT, "
            "status TEXT DEFAULT 'pending', created_at INTEGER NOT NULL, decided_at INTEGER DEFAULT 0)"
        )
        # 实时语音会话台账(按分钟计费):每次通话一行,起始即插入、结束更新用量。
        # 今日已用免费分钟 = SUM(free_minutes) WHERE started_ms>=当天0点(免费额度每日重置)。
        c.execute(
            "CREATE TABLE IF NOT EXISTS voice_sessions("
            "id TEXT PRIMARY KEY, user_id TEXT NOT NULL, model TEXT DEFAULT '', "
            "started_ms INTEGER NOT NULL, ended_ms INTEGER NOT NULL DEFAULT 0, "
            "minutes INTEGER NOT NULL DEFAULT 0, free_minutes INTEGER NOT NULL DEFAULT 0, "
            "paid_minutes INTEGER NOT NULL DEFAULT 0, credits INTEGER NOT NULL DEFAULT 0, "
            "end_reason TEXT DEFAULT '')"
        )
        c.execute("CREATE INDEX IF NOT EXISTS idx_voice_sessions_user ON voice_sessions(user_id, started_ms)")
        # 语音个性化(Phase 4):per-user 音色 + 人设。voice 为预设名或复刻 voice_id;persona 前置进 instructions。
        c.execute(
            "CREATE TABLE IF NOT EXISTS voice_prefs("
            "user_id TEXT PRIMARY KEY, voice TEXT DEFAULT '', persona TEXT DEFAULT '', "
            "cloned_voice TEXT DEFAULT '', updated_at INTEGER NOT NULL DEFAULT 0)"
        )
        # 视频生成任务归属:提交时记 video_id → 提交者(+上游),轮询只放行本人的任务(防越权读他人视频)。
        c.execute(
            "CREATE TABLE IF NOT EXISTS video_tasks("
            "video_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, provider TEXT DEFAULT '', "
            "ref_id TEXT DEFAULT '', created_at INTEGER NOT NULL)"
        )
        c.execute("CREATE INDEX IF NOT EXISTS idx_video_tasks_user ON video_tasks(user_id, created_at)")
        # 迁移:给已存在的 remote_devices 表补新列(幂等)
        for _col in (
            "push_token TEXT DEFAULT ''", "os_version TEXT DEFAULT ''",
            "app_version TEXT DEFAULT ''", "device_model TEXT DEFAULT ''",
            "battery_level INTEGER DEFAULT -1", "last_heartbeat_at INTEGER DEFAULT 0",
        ):
            try:
                c.execute(f"ALTER TABLE remote_devices ADD COLUMN {_col}")
            except sqlite3.OperationalError:
                pass
        # 迁移:给已存在的 registry_assets 表补自动审核相关列(幂等)。
        # moderation_status: '' | 'auto_rejected'(命中硬规则/qwen 判定明显违规,已自动 status='rejected')
        #                       | 'flagged'(代码扫描发现可疑模式,仍是 pending,供人工审核参考)
        for _col in ("moderation_status TEXT DEFAULT ''", "moderation_reason TEXT DEFAULT ''"):
            try:
                c.execute(f"ALTER TABLE registry_assets ADD COLUMN {_col}")
            except sqlite3.OperationalError:
                pass
        # 迁移:创作者分成相关列(幂等)。
        # author_earnings: 创作者累计收益积分(分成所得,仅消费不可提现,用于驱动 LLM 再创作)
        # download_count:  累计下载量(用于推荐权重排序)
        for _col in ("author_earnings INTEGER NOT NULL DEFAULT 0",
                     "download_count INTEGER NOT NULL DEFAULT 0"):
            try:
                c.execute(f"ALTER TABLE registry_assets ADD COLUMN {_col}")
            except sqlite3.OperationalError:
                pass
        # 迁移:广场帖 id 去斜杠(post/<x> → post_<x>),幂等。
        # 历史 bug:帖子 id 形如 "post/<hex>" 含斜杠,而 Starlette 单段路由 {post_id} 用 [^/]+
        # 不匹配斜杠 → 详情/点赞/收藏/评论全部 404(客户端把 id 直接拼进 /square/posts/<id>)。
        # 根治:把前缀从 "post/" 换成 "post_"(单段可路由),并同步迁移所有引用该 id 的表。
        # substr(x, 6):"post/" 是 5 字符,取第 6 位起即斜杠后的内容;只改 LIKE 'post/%' 的行,
        # 跑过一次再跑是 no-op。id→id、评论/点赞/收藏的 post_id 外键列一并改,保持引用一致。
        for _tbl, _col in (
            ("square_posts", "id"),
            ("square_comments", "post_id"),
            ("square_likes", "post_id"),
            ("square_favorites", "post_id"),
        ):
            try:
                c.execute(
                    f"UPDATE {_tbl} SET {_col} = 'post_' || substr({_col}, 6) "
                    f"WHERE {_col} LIKE 'post/%'"
                )
            except sqlite3.OperationalError:
                pass  # 表/列尚未建时跳过(正常不会到这:上面 CREATE TABLE IF NOT EXISTS 已建)
        # ── FTS5 全文搜索(广场帖子):中文用 unicode61 分词,自动同步触发器(仅索引 approved 帖) ──
        try:
            cur = c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='square_posts_fts'")
            if not cur.fetchone():
                c.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS square_posts_fts USING fts5("
                    "id UNINDEXED, title, content, tag, "
                    "tokenize='unicode61 remove_diacritics 2'"
                    ")"
                )
                c.execute(
                    "INSERT INTO square_posts_fts(rowid, id, title, content, tag) "
                    "SELECT rowid, id, title, COALESCE(content,''), COALESCE(tag,'') FROM square_posts WHERE status='approved'"
                )
            else:
                c.execute(
                    "DELETE FROM square_posts_fts WHERE id IN ("
                    "SELECT id FROM square_posts WHERE status != 'approved')"
                )
            c.execute("DROP TRIGGER IF EXISTS square_posts_fts_ai")
            c.execute("DROP TRIGGER IF EXISTS square_posts_fts_ad")
            c.execute("DROP TRIGGER IF EXISTS square_posts_fts_au")
            c.execute(
                "CREATE TRIGGER square_posts_fts_ai AFTER INSERT ON square_posts "
                "WHEN new.status = 'approved' BEGIN "
                "INSERT INTO square_posts_fts(rowid, id, title, content, tag) "
                "VALUES (new.rowid, new.id, new.title, COALESCE(new.content,''), COALESCE(new.tag,'')); END"
            )
            c.execute(
                "CREATE TRIGGER square_posts_fts_ad AFTER DELETE ON square_posts BEGIN "
                "DELETE FROM square_posts_fts WHERE rowid=old.rowid; END"
            )
            c.execute(
                "CREATE TRIGGER square_posts_fts_au AFTER UPDATE ON square_posts BEGIN "
                "DELETE FROM square_posts_fts WHERE rowid=old.rowid; "
                "INSERT INTO square_posts_fts(rowid, id, title, content, tag) "
                "SELECT new.rowid, new.id, new.title, COALESCE(new.content,''), COALESCE(new.tag,'') "
                "WHERE new.status = 'approved'; END"
            )
        except sqlite3.OperationalError:
            pass  # SQLite 未编译 FTS5 时降级到 LIKE
        # 浏览器跨设备云同步:每台设备每个 data_type 一行(upsert),按 updated_at 最新获胜。
        c.execute(
            "CREATE TABLE IF NOT EXISTS browser_sync("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "user_id TEXT NOT NULL, device_id TEXT NOT NULL, data_type TEXT NOT NULL, "
            "payload TEXT NOT NULL, "
            "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
            "updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
            "UNIQUE(user_id, device_id, data_type))"
        )
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_browser_sync_user ON browser_sync(user_id, data_type, updated_at)"
        )
        c.commit()

# StaticFiles mount follows _fts_search_post_ids below before router registration.

def _fts_search_post_ids(c: sqlite3.Connection, q: str) -> list[str] | None:
    try:
        fts_q = " ".join('"' + tok.replace('"', '""') + '"' for tok in re.split(r"\s+", q) if tok)
        if not fts_q:
            return None
        rows = c.execute(
            "SELECT f.id FROM square_posts_fts f "
            "INNER JOIN square_posts p ON p.id = f.id "
            "WHERE square_posts_fts MATCH ? AND p.status = 'approved' "
            "ORDER BY f.rank LIMIT 200",
            (fts_q,),
        ).fetchall()
        return [r["id"] for r in rows]
    except sqlite3.OperationalError:
        return None


# 静态文件服务:暴露 uploads/ 目录到 /static/<file>(图片 URL 用此前缀)
# 生产环境建议 nginx 直接 alias 此目录,跳过 Python 处理;本地直跑用此 mount。
# StaticFiles validates this path at import time, before startup callbacks run.
os.makedirs(UPLOAD_DIR, exist_ok=True)
app.mount(UPLOAD_URL_PREFIX, StaticFiles(directory=UPLOAD_DIR), name="static")


# ─────────────────────────── auth ───────────────────────────
def now_ms() -> int:
    return int(time.time() * 1000)

def _run_sync(func: Any, *args: Any) -> Any:
    """在 async 端点中将同步函数丢到线程池执行,避免阻塞事件循环。
    用法: result = await _run_sync(sync_func, arg1, arg2)"""
    return asyncio.to_thread(func, *args)



def client_ip(request: Request) -> str:
    """真实客户端 IP。X-Forwarded-For 最左段由客户端可伪造,故按可信代理跳数从右取:
    nginx 用 proxy_add_x_forwarded_for 把真实 socket IP 追加到 XFF 末尾,右数第
    TRUSTED_PROXIES 个才不可伪造。无 XFF 或跳数不足→回退连接 socket IP。"""
    sock = request.client.host if request.client else "?"
    if TRUSTED_PROXIES <= 0:
        return sock
    xff = request.headers.get("x-forwarded-for")
    if not xff:
        return sock
    parts = [p.strip() for p in xff.split(",") if p.strip()]
    return parts[-TRUSTED_PROXIES] if len(parts) >= TRUSTED_PROXIES else sock

_rate_limiter = create_rate_limit_backend()
_rl = _rate_limiter.buckets
remote_hub = RemoteRelayHub()


def rate_limit(key: str, limit: int, window_s: float) -> None:
    """同一 key 在 window_s 内最多 limit 次,超限抛 429(带 Retry-After 头)。"""
    enforce_rate_limit(_rate_limiter, key, limit, window_s)

def _token_version_ok(claims: dict[str, Any], row: sqlite3.Row) -> bool:
    """JWT 的 `tv` 声明必须等于用户当前 token_version。
    改造前签发的令牌无 `tv`,按 0 处理:在用户首次登出/被封前继续有效。"""
    try:
        return int(claims.get("tv", 0)) == int(row["token_version"] or 0)
    except (TypeError, ValueError):
        return False


def _claims_user_id(token: str) -> str:
    """可选身份识别(广场浏览等)与控制台复核:令牌有效且版本未被撤销时返回 user_id,否则空串。"""
    claims = jwt_decode(token, JWT_SECRET) if token else None
    if not claims or not claims.get("sub"):
        return ""
    with closing(db()) as c:
        row = c.execute("SELECT user_id, token_version FROM users WHERE user_id = ?",
                        (claims["sub"],)).fetchone()
    if row is None or not _token_version_ok(claims, row):
        return ""
    return row["user_id"]


def actor(authorization: str = Header(default="")) -> sqlite3.Row:
    """Verify the bearer JWT and load the user row, or 401."""
    token = authorization[7:] if authorization.lower().startswith("bearer ") else ""
    claims = jwt_decode(token, JWT_SECRET) if token else None
    if not claims:
        raise HTTPException(status_code=401, detail="invalid or expired token")
    with closing(db()) as c:
        row = c.execute("SELECT * FROM users WHERE user_id = ?", (claims.get("sub"),)).fetchone()
    if row is None:
        raise HTTPException(status_code=401, detail="unknown user")
    if row["banned"]:  # 封禁:令牌即刻作废,中转/账号接口全部拒绝
        raise HTTPException(status_code=403, detail="账号已被封禁")
    if not _token_version_ok(claims, row):  # 已登出/被撤销的会话
        raise HTTPException(status_code=401, detail="token revoked")
    return row


def user_from_bearer_token(token: str) -> sqlite3.Row | None:
    """Load a user row from a raw JWT token. Used by WebSocket endpoints."""
    claims = jwt_decode(token, JWT_SECRET) if token else None
    if not claims:
        return None
    with closing(db()) as c:
        row = c.execute("SELECT * FROM users WHERE user_id = ?", (claims.get("sub"),)).fetchone()
    if row is None or row["banned"] or not _token_version_ok(claims, row):
        return None
    return row


def _bump_token_version(user_id: str) -> None:
    with closing(db()) as c:
        c.execute("UPDATE users SET token_version = token_version + 1 WHERE user_id = ?", (user_id,))
        c.commit()


def _remote_secret_hash(secret: str) -> str:
    return hmac.new(DEVICE_TOKEN_SECRET.encode("utf-8"), secret.encode("utf-8"), hashlib.sha256).hexdigest()


def _new_pair_code(c: sqlite3.Connection) -> str:
    for _ in range(24):
        code = f"{secrets.randbelow(1_000_000):06d}"
        if not c.execute("SELECT 1 FROM remote_pair_codes WHERE code = ?", (code,)).fetchone():
            return code
    return f"{secrets.randbelow(1_000_000_000):09d}"

def _user(c: sqlite3.Connection, user_id: str) -> sqlite3.Row:
    return c.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()


def _total_available(c: sqlite3.Connection, user_id: str) -> int:
    """返回用户当前总可用额度(永久积分 + 当月赠送 + 今日免费额度)。"""
    row = _user(c, user_id)
    paid = int(row["credits"] or 0)
    gift = _gift_available(c, user_id)
    daily = _daily_free_available(c, user_id)
    return paid + gift + daily


def _record_credit_txn(
    c: sqlite3.Connection,
    user_id: str,
    delta: int,
    source: str,
    detail: str = "",
    ref_id: str = "",
    balance_after: int | None = None,
) -> int:
    """Record a credit change in the ledger and return the new balance.

    balance_after 默认取总可用额度(paid + gift + daily),使流水能反映用户真实可用余额。
    调用方也可显式传入固定值(例如只想记录永久积分余额)。
    """
    bal = _total_available(c, user_id) if balance_after is None else balance_after
    c.execute(
        "INSERT INTO credit_transactions(user_id, delta, balance_after, source, detail, ref_id, ts) "
        "VALUES(?,?,?,?,?,?,?)",
        (user_id, delta, bal, source, detail, ref_id, now_ms()),
    )
    return bal


def _grant_free(c: sqlite3.Connection, user_id: str, want: int, source: str = "", detail: str = "", ref_id: str = "") -> int:
    """发放免费积分,受每账号累计上限 FREE_CAP 约束。返回实际发放数。"""
    if not c.in_transaction:
        c.execute("BEGIN IMMEDIATE")
    row = c.execute("SELECT free_granted FROM users WHERE user_id = ?", (user_id,)).fetchone()
    used = int((row["free_granted"] if row else 0) or 0)
    grant = max(0, min(want, FREE_CAP - used))
    if grant:
        c.execute(
            "UPDATE users SET credits = credits + ?, free_granted = free_granted + ? WHERE user_id = ?",
            (grant, grant, user_id),
        )
        _record_credit_txn(c, user_id, grant, source or "free_grant", detail, ref_id)
    return grant


_INVITE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # 去掉易混的 0/O/1/I/L


def _gen_invite_code(c: sqlite3.Connection) -> str:
    for _ in range(12):
        code = "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(6))
        if not c.execute("SELECT 1 FROM users WHERE invite_code = ?", (code,)).fetchone():
            return code
    return "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(9))

APP_UPDATE_APK_PATH = os.environ.get(
    "APP_UPDATE_APK_PATH",
    os.path.join(os.path.dirname(__file__), "downloads", "octopus-app.apk"),
)
APP_UPDATE_VERSION_CODE = int(os.environ.get("APP_UPDATE_VERSION_CODE", "0") or "0")
APP_UPDATE_VERSION_NAME = os.environ.get("APP_UPDATE_VERSION_NAME", "")
APP_UPDATE_NOTES = os.environ.get("APP_UPDATE_NOTES", "")
APP_UPDATE_NOTES_FILE = os.environ.get("APP_UPDATE_NOTES_FILE", "")
APP_UPDATE_FORCE = os.environ.get("APP_UPDATE_FORCE", "").strip().lower() in ("1", "true", "yes")


def _normalize_cert_sha256(value: str | None) -> str:
    """签名证书 SHA-256 指纹 → 64 位小写 hex。apksigner/keytool 打印的 `AB:CD:…` 也认。"""
    return re.sub(r"[^0-9a-f]", "", (value or "").lower())


# 换签名迁移:1.0.0(versionCode 9–14)的签名密钥已遗失,1.1.0 起换了新密钥。系统拒绝把不同签名的
# APK 覆盖安装到旧版上(「应用未安装」),旧版用户只能先卸载再装。
#   APP_UPDATE_SIGNING_CERT_SHA256  这份 APK 的签名证书指纹(release.yml 的 Release 说明里有)。
#   APP_UPDATE_KEY_CHANGE_NOTES(_FILE)  发给「装的是另一把密钥签的包」的客户端的说明(先卸载、会丢什么)。
# 客户端从 1.1.0 起在查询里带 `cert`(自身签名证书指纹);不带的都是 1.0.0 及更早、旧密钥签的包。
# 不配 KEY_CHANGE_NOTES 时行为与以前完全一样。
APP_UPDATE_SIGNING_CERT_SHA256 = re.sub(r"[^0-9a-f]", "", os.environ.get("APP_UPDATE_SIGNING_CERT_SHA256", "").lower())
APP_UPDATE_KEY_CHANGE_NOTES = os.environ.get("APP_UPDATE_KEY_CHANGE_NOTES", "")
APP_UPDATE_KEY_CHANGE_NOTES_FILE = os.environ.get("APP_UPDATE_KEY_CHANGE_NOTES_FILE", "")

def _resolve_model(requested: str | None) -> tuple[str, dict[str, Any]]:
    """请求的 model → (规整后 model_id, spec)。目录外/未指定 → 回退 DEFAULT_MODEL(防拿 key 乱调)。
    FORCE_MODEL 非空时为运营硬锁:忽略客户端请求的 model,一律用 FORCE_MODEL(防前端切到贵的模型)。"""
    if FORCE_MODEL:
        requested = FORCE_MODEL
    model = requested or DEFAULT_MODEL
    spec = MODEL_SPEC.get(model)
    if spec is None:
        model = DEFAULT_MODEL
        spec = MODEL_SPEC.get(DEFAULT_MODEL) or {"multiplier": 0.2, "provider": "qwen"}
    return model, spec


def _today_str() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d")


def _daily_free_available(c: sqlite3.Connection, user_id: str) -> int:
    """返回用户今日剩余免费额度(积分)。"""
    if FREE_DAILY_CREDITS <= 0:
        return 0
    row = c.execute(
        "SELECT daily_free_used, daily_free_date FROM users WHERE user_id = ?", (user_id,)
    ).fetchone()
    if row is None:
        return FREE_DAILY_CREDITS
    if row["daily_free_date"] != _today_str():
        return FREE_DAILY_CREDITS
    return max(0, FREE_DAILY_CREDITS - int(row["daily_free_used"] or 0))


def _consume_daily_free(c: sqlite3.Connection, user_id: str, want: int) -> int:
    """原子扣减今日免费额度,返回实际抵扣的积分数(0..want)。"""
    avail = _daily_free_available(c, user_id)
    take = min(avail, max(0, want))
    if take:
        c.execute(
            "UPDATE users SET daily_free_used = CASE WHEN daily_free_date = ? "
            "THEN daily_free_used + ? ELSE ? END, "
            "daily_free_date = ? WHERE user_id = ?",
            (_today_str(), take, take, _today_str(), user_id),
        )
        _record_credit_txn(c, user_id, -take, source="daily_consume",
                           detail="每日免费额度抵扣", ref_id="")
    return take


def _refund_daily_free(c: sqlite3.Connection, user_id: str, amount: int) -> int:
    """退回本日免费额度(最多退到 FREE_DAILY_CREDITS),用于预留后实际用量较低或请求失败。"""
    if amount <= 0 or FREE_DAILY_CREDITS <= 0:
        return 0
    row = c.execute(
        "SELECT daily_free_used, daily_free_date FROM users WHERE user_id = ?", (user_id,)
    ).fetchone()
    if row is None or row["daily_free_date"] != _today_str():
        return 0
    used = max(0, int(row["daily_free_used"] or 0))
    refund = min(used, amount)
    if refund:
        c.execute("UPDATE users SET daily_free_used = daily_free_used - ? WHERE user_id = ?", (refund, user_id))
        _record_credit_txn(c, user_id, refund, source="daily_refund",
                           detail="每日免费额度退还", ref_id="")
    return refund


def _this_month() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m")


def _gift_available(c: sqlite3.Connection, user_id: str) -> int:
    """赠送积分余额(仅当月有效;跨月即视为 0 —— 即"月底清零")。"""
    row = c.execute("SELECT gift_credits, gift_month FROM users WHERE user_id = ?", (user_id,)).fetchone()
    if row is None or row["gift_month"] != _this_month():
        return 0
    return max(0, int(row["gift_credits"] or 0))


def _consume_gift(c: sqlite3.Connection, user_id: str, want: int) -> int:
    """原子扣减当月赠送积分,返回实际抵扣数(0..want)。赠送优先于永久积分消费。"""
    avail = _gift_available(c, user_id)
    take = min(avail, max(0, want))
    if take:
        c.execute("UPDATE users SET gift_credits = gift_credits - ?, gift_month = ? WHERE user_id = ?",
                  (take, _this_month(), user_id))
        _record_credit_txn(c, user_id, -take, source="gift_consume",
                           detail="月度赠送积分抵扣", ref_id="")
    return take


def _refund_gift(c: sqlite3.Connection, user_id: str, amount: int) -> int:
    """退回当月赠送积分。跨月不退,避免把已过期权益复活。"""
    if amount <= 0:
        return 0
    row = c.execute("SELECT gift_month FROM users WHERE user_id = ?", (user_id,)).fetchone()
    if row is None or row["gift_month"] != _this_month():
        return 0
    c.execute("UPDATE users SET gift_credits = gift_credits + ?, gift_month = ? WHERE user_id = ?",
              (amount, _this_month(), user_id))
    _record_credit_txn(c, user_id, amount, source="gift_refund",
                       detail="月度赠送积分退还", ref_id="")
    return amount


def _reserve_usage_credits(user_id: str, hold: int, ref_id: str = "") -> dict[str, int] | None:
    """按优先级预留一次调用的额度:月度赠送 → 每日免费 → 永久积分。余额不足时原样回滚。"""
    if hold <= 0:
        return {"gift": 0, "daily": 0, "paid": 0}
    with closing(db()) as c:
        c.execute("BEGIN IMMEDIATE")
        gift = _consume_gift(c, user_id, hold)
        daily = _consume_daily_free(c, user_id, hold - gift) if FREE_DAILY_CREDITS > 0 else 0
        paid = max(0, hold - gift - daily)
        if paid:
            cur = c.execute(
                "UPDATE users SET credits = credits - ? WHERE user_id = ? AND credits >= ?",
                (paid, user_id, paid),
            )
            if cur.rowcount == 0:
                c.rollback()
                return None
            _record_credit_txn(c, user_id, -paid, source="usage_hold", detail="预扣积分", ref_id=ref_id)
        c.commit()
        return {"gift": gift, "daily": daily, "paid": paid}


def _reserve_credits(user_id: str, hold: int, source: str = "usage_hold", ref_id: str = "") -> bool:
    """原子预扣 hold 积分(余额够才扣)。并发请求各自预扣 → 一旦余额覆盖不了下一个请求的
    worst-case 预扣就被拒,杜绝「调用前判余额>0、扣费在响应后」导致的并发超额消费。"""
    if hold <= 0:
        return True
    with closing(db()) as c:
        c.execute("BEGIN IMMEDIATE")
        cur = c.execute(
            "UPDATE users SET credits = credits - ? WHERE user_id = ? AND credits >= ?",
            (hold, user_id, hold),
        )
        if cur.rowcount > 0:
            _record_credit_txn(c, user_id, -hold, source=source, detail="预扣积分", ref_id=ref_id)
        c.commit()
        return cur.rowcount > 0


def _reconcile_usage(user_id: str, model: str, tin: int, tout: int, mult: float, hold: int,
                     free: bool = False, ref_id: str = "", free_credits_used: int = 0,
                     reserved: dict[str, int] | None = None) -> int:
    """按实际用量结算:退还(预扣 hold − 实际 cost),记 usage_log 与积分流水。返回实际消耗。
    tin=tout=0(上游报错/异常)时 actual=0 → 全额退还预扣。free=True(无限额度白名单)→ actual 恒 0,仍记 usage。
    reserved:新链路的分桶预留;free_credits_used 仅保留给旧测试/兼容调用。"""
    raw_actual = 0 if free else (
        max(1, math.ceil((tin + tout) / 1000 * CREDITS_PER_1K_TOKENS * mult)) if (tin + tout) else 0
    )
    if reserved is None:
        actual = max(0, raw_actual - free_credits_used) if not free else 0
        refund = hold - actual
        with closing(db()) as c:
            c.execute("BEGIN IMMEDIATE")
            if refund:
                c.execute("UPDATE users SET credits = MAX(0, credits + ?) WHERE user_id = ?", (refund, user_id))
                _record_credit_txn(c, user_id, refund, source="usage_refund",
                                   detail=f"模型 {model} 预扣退还", ref_id=ref_id)
            if (tin + tout) > 0:
                c.execute(
                    "INSERT INTO usage_log(user_id, model, tokens_in, tokens_out, credits, ts) "
                    "VALUES(?,?,?,?,?,?)",
                    (user_id, model, tin, tout, raw_actual, now_ms()),
                )
            c.commit()
        return actual

    total_reserved = int(reserved.get("gift", 0)) + int(reserved.get("daily", 0)) + int(reserved.get("paid", 0))
    actual = 0 if free else min(raw_actual, total_reserved)
    remaining = actual
    gift_used = min(int(reserved.get("gift", 0)), remaining)
    remaining -= gift_used
    daily_used = min(int(reserved.get("daily", 0)), remaining)
    remaining -= daily_used
    paid_used = min(int(reserved.get("paid", 0)), remaining)
    with closing(db()) as c:
        c.execute("BEGIN IMMEDIATE")
        gift_refund = int(reserved.get("gift", 0)) - gift_used
        daily_refund = int(reserved.get("daily", 0)) - daily_used
        paid_refund = int(reserved.get("paid", 0)) - paid_used
        _refund_gift(c, user_id, gift_refund)
        _refund_daily_free(c, user_id, daily_refund)
        if paid_refund:
            c.execute("UPDATE users SET credits = credits + ? WHERE user_id = ?", (paid_refund, user_id))
            _record_credit_txn(c, user_id, paid_refund, source="usage_refund",
                               detail=f"模型 {model} 预扣退还", ref_id=ref_id)
        if (tin + tout) > 0:  # 有真实用量就记一条(便于看调用量/成本)
            c.execute(
                "INSERT INTO usage_log(user_id, model, tokens_in, tokens_out, credits, ts) "
                "VALUES(?,?,?,?,?,?)",
                (user_id, model, tin, tout, raw_actual, now_ms()),
            )
        c.commit()
    return actual

# ─────────────────────────── 管理后台(/admin) ───────────────────────────
# 注:admin_guard 必须定义在所有 @app 装饰的 admin 路由之前 —— Depends(admin_guard) 在
# 函数定义(装饰器求值)时即被引用,若晚于路由定义会 NameError 导致整个模块无法 import。
def admin_guard(request: Request, x_admin_token: str = Header(default="")) -> bool:
    """管理鉴权:未设 ADMIN_TOKEN → 503(默认关闭);口令错 → 401。
    可信来源 IP 限流防爆破 + 可选 IP 白名单 + 常数时间(字节)比较。"""
    if not ADMIN_TOKEN:
        raise HTTPException(status_code=503, detail="管理后台未启用(未设 ADMIN_TOKEN)")
    ip = client_ip(request)
    rate_limit(f"admin:{ip}", 120, 60)  # 同 IP 每分钟 120 次(基于不可伪造的可信 IP)
    if ADMIN_IP_ALLOWLIST and ip not in ADMIN_IP_ALLOWLIST:
        raise HTTPException(status_code=403, detail="forbidden")
    # encode 成字节再比:compare_digest 对非 ASCII str 会抛 TypeError(→500),字节则恒定时间且不抛
    if not hmac.compare_digest(x_admin_token.encode("utf-8"), ADMIN_TOKEN.encode("utf-8")):
        raise HTTPException(status_code=401, detail="管理口令错误")
    return True

from routes_admin import (  # noqa: E402, F401
    INTENT_TAGS,
    _admin_log,
    _collect_analysis,
    _csv_cell,
    _extract_json_array,
    _fire_bg,
    _profit_snapshot,
    _qwen_complete,
    _tag_intent,
    router as admin_router,
)
from routes_auth_account import (  # noqa: E402, F401
    BROWSER_SYNC_DATA_TYPES,
    BROWSER_SYNC_HISTORY_LIMIT,
    BROWSER_SYNC_MAX_PAYLOAD,
    CRASH_REPORT_MAX_BYTES,
    CRASH_STACK_TRACE_MAX_CHARS,
    _browser_sync_truncate_history,
    _valid_email,
    router as auth_account_router,
    send_email,
    send_sms,
)
from routes_billing_downloads import (  # noqa: E402, F401
    _client_needs_reinstall,
    _create_cashier,
    _file_sha256,
    _goods_amount_minor,
    _goods_credits,
    _normalize_cert_sha256,
    _normalize_currency,
    _payment_configured,
    _present_goods,
    _settle,
    _stripe_checkout_url,
    _stripe_verify_sig,
    _stripe_webhook,
    _text_setting,
    router as billing_downloads_router,
)
from routes_llm_proxy import (  # noqa: E402, F401
    _agnes_upstream,
    _charge_media,
    _log_media,
    _record_video_task,
    _refund_media,
    _video_task_owned,
    router as llm_proxy_router,
)
from routes_remote_voice import (  # noqa: E402, F401
    VOICE_CLIENT_TOOLS,
    VOICE_TOOLS,
    VOICE_TOOL_TIMEOUT_S,
    _VoiceMeter,
    _enroll_voice_id,
    _execute_voice_tool,
    _handle_voice_tool_call,
    _load_remote_device,
    _load_site,
    _open_upstream_voice_ws,
    _relay_client_tool,
    _remote_close_user,
    _remote_link_authorized,
    _site_public_url,
    _touch_remote_device_last_seen,
    _utc_day_start_ms,
    _voice_finish,
    _voice_free_used_today,
    _voice_origin_ok,
    _voice_reject,
    _voice_relay,
    _voice_session_config,
    _ws_bearer_token,
    router as remote_voice_router,
)
from routes_square_registry import (  # noqa: E402, F401
    MAX_MINIAPP_HTML_BYTES,
    MAX_PLUGIN_BODY_BYTES,
    _display_handle,
    _from_opaque_uid,
    _is_admin,
    _load_acquirable,
    _notify,
    _opaque_uid,
    _parse_qwen_verdict,
    _present_miniapp_as_post,
    _present_post,
    _qwen_moderate,
    _registry_row_to_asset,
    _safe_reencode_image,
    _scan_code_patterns,
    _scan_keywords,
    _validate_image_header,
    _viewer,
    router as square_registry_router,
)

for _subrouter in (
    auth_account_router,
    remote_voice_router,
    square_registry_router,
    billing_downloads_router,
    llm_proxy_router,
    admin_router,
):
    app.router.routes.extend(_subrouter.routes)
app.router._mark_routes_changed()
