"""Auth, account, device, browser sync, crash report, invite, and config routes."""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request

router = APIRouter()

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
OTP_MAX_FAILED_ATTEMPTS = 5

BROWSER_SYNC_MAX_PAYLOAD = 256 * 1024
BROWSER_SYNC_HISTORY_LIMIT = 500
BROWSER_SYNC_DATA_TYPES = ("bookmark", "history", "tab")

CRASH_REPORT_MAX_BYTES = 32 * 1024
CRASH_STACK_TRACE_MAX_CHARS = 8000


from app import actor as _actor_dep

def _core() -> Any:
    import app as _m

    return _m


def _valid_email(s: str) -> bool:
    # 严格白名单字符:从源头挡住换行/控制符/HTML 字符进入 users.email(否则污染 CSV 导出与后台 UI)
    return bool(_EMAIL_RE.match(s)) and len(s) <= 254


def send_sms(mobile: str, code: str) -> None:
    """Real provider goes here (aliyun/tencent). Mock just no-ops (code返回给前端/log)."""
    m = _core()
    if m.SMS_PROVIDER == "mock":
        print(f"[sms-mock] {mobile} -> {code}")
        return
    raise HTTPException(status_code=500, detail=f"SMS provider '{m.SMS_PROVIDER}' not wired yet")


def send_email(email: str, code: str) -> None:
    """Mock 打印;生产 EMAIL_PROVIDER=smtp 走 SMTP。"""
    m = _core()
    if m.EMAIL_PROVIDER == "mock":
        print(f"[email-mock] {email} -> {code}")
        return
    if m.EMAIL_PROVIDER == "smtp":
        import smtplib
        from email.mime.text import MIMEText

        msg = MIMEText(f"你的登录验证码是 {code},5 分钟内有效。", _charset="utf-8")
        msg["Subject"] = "登录验证码"
        msg["From"] = m.SMTP_FROM or m.SMTP_USER
        msg["To"] = email
        sender = msg["From"]
        if m.SMTP_PORT == 465:
            with smtplib.SMTP_SSL(m.SMTP_HOST, m.SMTP_PORT, timeout=20) as s:
                if m.SMTP_USER:
                    s.login(m.SMTP_USER, m.SMTP_PASS)
                s.sendmail(sender, [email], msg.as_string())
        else:
            with smtplib.SMTP(m.SMTP_HOST, m.SMTP_PORT, timeout=20) as s:
                s.starttls()
                if m.SMTP_USER:
                    s.login(m.SMTP_USER, m.SMTP_PASS)
                s.sendmail(sender, [email], msg.as_string())
        return
    raise HTTPException(status_code=500, detail=f"email provider '{m.EMAIL_PROVIDER}' not wired yet")


@router.post("/auth/sms/send")
def sms_send(body: dict[str, Any], request: Request) -> dict[str, Any]:
    m = _core()
    if m.SMS_PROVIDER == "mock":
        raise HTTPException(status_code=403, detail="短信登录未开放")
    mobile = str(body.get("mobile", "")).strip()
    if len(mobile) != 11 or not mobile.isdigit():
        raise HTTPException(status_code=400, detail="invalid mobile")
    m.rate_limit(f"sms_send:{mobile}", 1, 60)
    m.rate_limit(f"sms_send_ip:{m.client_ip(request)}", 10, 3600)
    code = m.SMS_MOCK_CODE if m.SMS_PROVIDER == "mock" else f"{secrets.randbelow(1000000):06d}"
    with closing(m.db()) as c:
        c.execute(
            "INSERT INTO sms_codes(mobile, code, expire_at, failed_attempts) VALUES(?,?,?,0) "
            "ON CONFLICT(mobile) DO UPDATE SET code=excluded.code, expire_at=excluded.expire_at, failed_attempts=0",
            (mobile, code, m.now_ms() + 300_000),
        )
        c.commit()
    try:
        m.send_sms(mobile, code)
    except Exception:
        with closing(m.db()) as c:
            c.execute("DELETE FROM sms_codes WHERE mobile = ?", (mobile,))
            c.commit()
        raise
    out = {"ok": True, "ttlSeconds": 300}
    if m.SMS_PROVIDER == "mock":
        out["devCode"] = code
    return out


@router.post("/auth/sms/login")
def sms_login(body: dict[str, Any], request: Request) -> dict[str, Any]:
    m = _core()
    if m.SMS_PROVIDER == "mock":
        raise HTTPException(status_code=403, detail="短信登录未开放")
    mobile = str(body.get("mobile", "")).strip()
    code = str(body.get("code", "")).strip()
    m.rate_limit(f"sms_login:{mobile}", 10, 600)
    m.rate_limit(f"sms_login_ip:{m.client_ip(request)}", 30, 600)
    with closing(m.db()) as c:
        c.execute("BEGIN IMMEDIATE")
        rec = c.execute("SELECT * FROM sms_codes WHERE mobile = ?", (mobile,)).fetchone()
        ok = rec is not None and hmac.compare_digest(str(rec["code"]), code) and rec["expire_at"] >= m.now_ms()
        if not ok:
            if rec is not None:
                attempts = int(rec["failed_attempts"] or 0) + 1
                if attempts >= OTP_MAX_FAILED_ATTEMPTS:
                    c.execute("DELETE FROM sms_codes WHERE mobile = ?", (mobile,))
                else:
                    c.execute("UPDATE sms_codes SET failed_attempts = ? WHERE mobile = ?", (attempts, mobile))
            c.commit()
            raise HTTPException(status_code=400, detail="验证码错误或已过期")
        user = c.execute("SELECT * FROM users WHERE mobile = ?", (mobile,)).fetchone()
        if user is not None and user["banned"]:
            c.rollback()
            raise HTTPException(status_code=403, detail="账号已被封禁")
        is_new = user is None
        tv = 0 if is_new else int(user["token_version"] or 0)
        if is_new:
            uid = "u_" + secrets.token_hex(8)
            c.execute(
                "INSERT INTO users(user_id, mobile, nickname, credits, created_at, invite_code) "
                "VALUES(?,?,?,?,?,?)",
                (uid, mobile, f"用户{mobile[-4:]}", 0, m.now_ms(), m._gen_invite_code(c)),
            )
            m._grant_free(c, uid, m.get_config("signup_bonus", m.SIGNUP_BONUS), source="signup", detail="新用户注册礼")
        else:
            uid = user["user_id"]
        c.execute("DELETE FROM sms_codes WHERE mobile = ?", (mobile,))
        c.commit()
    token = m.jwt_encode(
        {"sub": uid, "mobile": mobile, "tv": tv, "iat": int(time.time()),
         "exp": int(time.time()) + m.JWT_EXPIRE_SECONDS},
        m.JWT_SECRET,
    )
    return {"token": token, "userId": uid, "mobile": mobile, "isNewUser": is_new,
            "nickname": f"用户{mobile[-4:]}"}


@router.post("/auth/email/send")
def email_send(body: dict[str, Any], request: Request) -> dict[str, Any]:
    m = _core()
    if m.EMAIL_PROVIDER == "mock" and not m.ALLOW_MOCK_AUTH:
        raise HTTPException(status_code=403, detail="邮箱登录未开放")
    email = str(body.get("email", "")).strip().lower()
    if not _valid_email(email):
        raise HTTPException(status_code=400, detail="invalid email")
    m.rate_limit(f"email_send:{email}", 1, 60)
    m.rate_limit(f"email_send_ip:{m.client_ip(request)}", 10, 3600)
    code = m.EMAIL_MOCK_CODE if m.EMAIL_PROVIDER == "mock" else f"{secrets.randbelow(1000000):06d}"
    with closing(m.db()) as c:
        c.execute(
            "INSERT INTO email_codes(email, code, expire_at, failed_attempts) VALUES(?,?,?,0) "
            "ON CONFLICT(email) DO UPDATE SET code=excluded.code, expire_at=excluded.expire_at, failed_attempts=0",
            (email, code, m.now_ms() + 300_000),
        )
        c.commit()
    try:
        m.send_email(email, code)
    except HTTPException:
        with closing(m.db()) as c:
            c.execute("DELETE FROM email_codes WHERE email = ?", (email,))
            c.commit()
        raise
    except Exception as exc:  # noqa: BLE001 — SMTP 授权/网络失败时不要暴露裸 500
        with closing(m.db()) as c:
            c.execute("DELETE FROM email_codes WHERE email = ?", (email,))
            c.commit()
        raise HTTPException(status_code=502, detail="email send failed") from exc
    out = {"ok": True, "ttlSeconds": 300}
    if m.EMAIL_PROVIDER == "mock":
        out["devCode"] = code
    return out


@router.post("/auth/email/login")
def email_login(body: dict[str, Any], request: Request) -> dict[str, Any]:
    m = _core()
    if m.EMAIL_PROVIDER == "mock" and not m.ALLOW_MOCK_AUTH:
        raise HTTPException(status_code=403, detail="邮箱登录未开放")
    email = str(body.get("email", "")).strip().lower()
    code = str(body.get("code", "")).strip()
    m.rate_limit(f"email_login:{email}", 10, 600)
    m.rate_limit(f"email_login_ip:{m.client_ip(request)}", 30, 600)
    with closing(m.db()) as c:
        c.execute("BEGIN IMMEDIATE")
        rec = c.execute("SELECT * FROM email_codes WHERE email = ?", (email,)).fetchone()
        ok = rec is not None and hmac.compare_digest(str(rec["code"]), code) and rec["expire_at"] >= m.now_ms()
        if not ok:
            if rec is not None:
                attempts = int(rec["failed_attempts"] or 0) + 1
                if attempts >= OTP_MAX_FAILED_ATTEMPTS:
                    c.execute("DELETE FROM email_codes WHERE email = ?", (email,))
                else:
                    c.execute("UPDATE email_codes SET failed_attempts = ? WHERE email = ?", (attempts, email))
            c.commit()
            raise HTTPException(status_code=400, detail="验证码错误或已过期")
        user = c.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if user is not None and user["banned"]:
            c.rollback()
            raise HTTPException(status_code=403, detail="账号已被封禁")
        is_new = user is None
        tv = 0 if is_new else int(user["token_version"] or 0)
        nick = email.split("@")[0]
        if is_new:
            uid = "u_" + secrets.token_hex(8)
            c.execute(
                "INSERT INTO users(user_id, email, nickname, credits, created_at, invite_code) "
                "VALUES(?,?,?,?,?,?)",
                (uid, email, nick, 0, m.now_ms(), m._gen_invite_code(c)),
            )
            m._grant_free(c, uid, m.get_config("signup_bonus", m.SIGNUP_BONUS), source="signup", detail="新用户注册礼")
        else:
            uid = user["user_id"]
            nick = user["nickname"] or nick
        c.execute("DELETE FROM email_codes WHERE email = ?", (email,))
        c.commit()
    token = m.jwt_encode(
        {"sub": uid, "email": email, "tv": tv, "iat": int(time.time()),
         "exp": int(time.time()) + m.JWT_EXPIRE_SECONDS},
        m.JWT_SECRET,
    )
    return {"token": token, "userId": uid, "mobile": "", "email": email,
            "isNewUser": is_new, "nickname": nick}


@router.post("/auth/logout")
async def auth_logout(u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    """真登出:token_version +1 使该用户所有已签发 JWT(含其他设备)立即失效并断开在线远控连接。"""
    m = _core()
    m._bump_token_version(u["user_id"])
    await m._remote_close_user(u["user_id"])
    return {"ok": True}


@router.get("/account/profile")
def profile(u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    return {"userId": u["user_id"], "mobile": u["mobile"], "nickname": u["nickname"], "avatar": None}


@router.post("/account/nickname")
def set_nickname(body: dict[str, Any], u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    """改昵称:社区/榜单/帖子作者名都读这个。1-24 字,去首尾空白。"""
    m = _core()
    nick = str(body.get("nickname", "")).strip()
    if not (1 <= len(nick) <= 24):
        raise HTTPException(status_code=400, detail="昵称需 1-24 个字符")
    with closing(m.db()) as c:
        c.execute("UPDATE users SET nickname = ? WHERE user_id = ?", (nick, u["user_id"]))
        c.commit()
    return {"userId": u["user_id"], "mobile": u["mobile"], "nickname": nick, "avatar": None}


@router.get("/account/balance")
def balance(u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    active = u["member_expire_at"] > m.now_ms()
    with closing(m.db()) as c:
        gift = m._gift_available(c, u["user_id"])
    paid = int(u["credits"] or 0)
    return {"credits": paid + gift, "paidCredits": paid, "giftCredits": gift,
            "membershipActive": active,
            "membershipExpireAt": u["member_expire_at"] if active else 0}


@router.post("/account/daily-claim")
def daily_claim(u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    today = time.strftime("%Y-%m-%d", time.gmtime())
    with closing(m.db()) as c:
        c.execute("BEGIN IMMEDIATE")
        guard = c.execute(
            "UPDATE users SET last_claim_day = ? WHERE user_id = ? AND last_claim_day <> ?",
            (today, u["user_id"], today),
        )
        granted = (
            m._grant_free(c, u["user_id"], m.get_config("daily_bonus", m.DAILY_BONUS),
                          source="daily", detail=f"每日签到 {today}")
            if guard.rowcount > 0 else 0
        )
        c.commit()
        bal = m._user(c, u["user_id"])["credits"]
    return {"claimed": granted > 0, "credits": granted, "balance": bal}


@router.get("/account/membership")
def membership(u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    now = m.now_ms()
    active = u["member_expire_at"] > now
    remaining_ms = max(0, u["member_expire_at"] - now) if active else 0
    remaining_days = remaining_ms // (24 * 3600 * 1000)
    with closing(m.db()) as c:
        free_avail = m._daily_free_available(c, u["user_id"])
    return {
        "active": active,
        "expireAt": u["member_expire_at"] if active else 0,
        "remainingDays": int(remaining_days),
        "benefits": (
            ["解锁自有模型(BYO)", "不消耗平台积分"]
            + (["每日免费额度"] if m.FREE_DAILY_CREDITS > 0 else [])
        ),
        "dailyFreeCredits": m.FREE_DAILY_CREDITS,
        "dailyFreeRemaining": free_avail,
    }


@router.get("/account/credits/transactions")
def credit_transactions(
    limit: int = 50,
    offset: int = 0,
    u: sqlite3.Row = Depends(_actor_dep),
) -> dict[str, Any]:
    m = _core()
    limit = max(1, min(200, limit))
    offset = max(0, offset)
    with closing(m.db()) as c:
        rows = c.execute(
            "SELECT id, delta, balance_after, source, detail, ref_id, ts FROM credit_transactions "
            "WHERE user_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
            (u["user_id"], limit, offset),
        ).fetchall()
        total = c.execute(
            "SELECT COUNT(*) n FROM credit_transactions WHERE user_id = ?", (u["user_id"],)
        ).fetchone()["n"]
    return {
        "total": total,
        "items": [
            {
                "id": r["id"],
                "delta": r["delta"],
                "balanceAfter": r["balance_after"],
                "source": r["source"],
                "detail": r["detail"],
                "refId": r["ref_id"],
                "ts": r["ts"],
            }
            for r in rows
        ],
    }


@router.get("/account/usage")
def account_usage(
    limit: int = 50,
    offset: int = 0,
    u: sqlite3.Row = Depends(_actor_dep),
) -> dict[str, Any]:
    m = _core()
    limit = max(1, min(200, limit))
    offset = max(0, offset)
    with closing(m.db()) as c:
        rows = c.execute(
            "SELECT id, model, tokens_in, tokens_out, credits, ts FROM usage_log "
            "WHERE user_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
            (u["user_id"], limit, offset),
        ).fetchall()
        total = c.execute(
            "SELECT COUNT(*) n FROM usage_log WHERE user_id = ?", (u["user_id"],)
        ).fetchone()["n"]
        agg = c.execute(
            "SELECT COALESCE(SUM(tokens_in),0) tin, COALESCE(SUM(tokens_out),0) tout, "
            "COALESCE(SUM(credits),0) spent, COUNT(*) calls FROM usage_log WHERE user_id = ?",
            (u["user_id"],),
        ).fetchone()
    return {
        "total": total,
        "summary": {
            "tokensIn": agg["tin"],
            "tokensOut": agg["tout"],
            "credits": agg["spent"],
            "calls": agg["calls"],
        },
        "items": [dict(r) for r in rows],
    }


@router.post("/device/register")
def device_register(body: dict[str, Any], u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    raw_device_id = str(body.get("deviceId", "")).strip()
    if raw_device_id and not _DEVICE_ID_RE.fullmatch(raw_device_id):
        raise HTTPException(status_code=400, detail="deviceId 格式非法")
    device_id = raw_device_id or ("d_" + secrets.token_hex(8))
    device_name = str(body.get("deviceName") or body.get("name") or "").strip()[:64] or "Octopus Mobile"
    push_token = str(body.get("pushToken", "")).strip()[:512]
    os_version = str(body.get("osVersion") or body.get("os_version") or "").strip()[:32]
    app_version = str(body.get("appVersion") or body.get("app_version") or "").strip()[:32]
    device_model = str(body.get("deviceModel") or body.get("model") or "").strip()[:64]
    secret = "dt_" + secrets.token_urlsafe(32)
    ts = m.now_ms()
    with closing(m.db()) as c:
        c.execute("BEGIN IMMEDIATE")
        existing = c.execute("SELECT user_id FROM remote_devices WHERE device_id = ?", (device_id,)).fetchone()
        if existing and existing["user_id"] != u["user_id"]:
            c.rollback()
            raise HTTPException(status_code=409, detail="该设备已绑定到其他账号,无法夺取所有权")
        c.execute(
            "INSERT INTO remote_devices(device_id, user_id, device_name, token_hash, created_at, last_seen, "
            "revoked, push_token, os_version, app_version, device_model) "
            "VALUES(?,?,?,?,?,?,0,?,?,?,?) "
            "ON CONFLICT(device_id) DO UPDATE SET device_name=excluded.device_name, "
            "token_hash=excluded.token_hash, last_seen=excluded.last_seen, revoked=0, "
            "push_token=excluded.push_token, os_version=excluded.os_version, "
            "app_version=excluded.app_version, device_model=excluded.device_model",
            (device_id, u["user_id"], device_name, m._remote_secret_hash(secret), ts, ts,
             push_token, os_version, app_version, device_model),
        )
        c.commit()
    return {"deviceId": device_id, "deviceToken": secret, "deviceName": device_name}


@router.post("/device/heartbeat")
def device_heartbeat(body: dict[str, Any], u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    device_id = str(body.get("deviceId", "")).strip()
    battery = body.get("battery")
    battery = int(battery) if isinstance(battery, int) else -1
    is_charging = bool(body.get("isCharging"))
    current_app = str(body.get("currentApp", "")).strip()[:128]
    screen_hash = str(body.get("screenHash", "")).strip()[:64]
    if not device_id:
        raise HTTPException(status_code=400, detail="deviceId 必填")
    ts = m.now_ms()
    with closing(m.db()) as c:
        cur = c.execute(
            "UPDATE remote_devices SET last_seen = ?, last_heartbeat_at = ?, battery_level = ? "
            "WHERE device_id = ? AND user_id = ? AND revoked = 0",
            (ts, ts, battery, device_id, u["user_id"]),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="设备不存在或已撤销")
        c.commit()
    return {"ok": True, "serverTs": m.now_ms(), "battery": battery, "charging": is_charging,
            "currentApp": current_app, "screenHash": screen_hash}


@router.post("/device/report")
def device_report(body: dict[str, Any], u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    device_id = str(body.get("deviceId", "")).strip()
    report_type = str(body.get("type", "")).strip()[:32]
    payload = body.get("payload", {})
    if not device_id or not report_type:
        raise HTTPException(status_code=400, detail="deviceId 和 type 必填")
    payload_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))[:8192]
    with closing(m.db()) as c:
        dev = c.execute(
            "SELECT 1 FROM remote_devices WHERE device_id = ? AND user_id = ? AND revoked = 0",
            (device_id, u["user_id"]),
        ).fetchone()
        if dev is None:
            raise HTTPException(status_code=404, detail="设备不存在或已撤销")
        c.execute(
            "INSERT INTO device_reports(user_id, device_id, report_type, payload, ts) VALUES(?,?,?,?,?)",
            (u["user_id"], device_id, report_type, payload_json, m.now_ms()),
        )
        c.commit()
    return {"ok": True}


@router.get("/device/{device_id}/status")
def device_status(device_id: str, u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    with closing(m.db()) as c:
        row = c.execute(
            "SELECT device_id, device_name, created_at, last_seen, last_heartbeat_at, "
            "battery_level, os_version, app_version, device_model, revoked FROM remote_devices "
            "WHERE device_id = ? AND user_id = ?",
            (device_id, u["user_id"]),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="设备不存在")
    return {
        "deviceId": row["device_id"],
        "deviceName": row["device_name"],
        "createdAt": row["created_at"],
        "lastSeen": row["last_seen"],
        "lastHeartbeatAt": row["last_heartbeat_at"],
        "batteryLevel": row["battery_level"],
        "osVersion": row["os_version"],
        "appVersion": row["app_version"],
        "deviceModel": row["device_model"],
        "revoked": bool(row["revoked"]),
    }


def _browser_sync_truncate_history(payload_json: str) -> str:
    """history payload 截断到最近 500 条(按 visitedTs 降序),其余 data_type 原样返回。"""
    try:
        items = json.loads(payload_json)
    except (ValueError, TypeError):
        return payload_json
    if not isinstance(items, list):
        return payload_json

    def _ts(it: Any) -> int:
        if isinstance(it, dict):
            v = it.get("visitedTs") or it.get("visited_ts") or 0
            try:
                return int(v)
            except (ValueError, TypeError):
                return 0
        return 0

    items.sort(key=_ts, reverse=True)
    return json.dumps(items[:BROWSER_SYNC_HISTORY_LIMIT], ensure_ascii=False, separators=(",", ":"))


@router.post("/api/browser/sync/push")
def browser_sync_push(body: dict[str, Any], u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    m.rate_limit(f"bsync_push:{u['user_id']}", 60, 60)
    device_id = str(body.get("deviceId", "")).strip()
    data_type = str(body.get("dataType", "")).strip()
    payload = body.get("payload")
    if not device_id or not data_type:
        raise HTTPException(status_code=400, detail="deviceId 和 dataType 必填")
    if data_type not in BROWSER_SYNC_DATA_TYPES:
        raise HTTPException(status_code=400, detail="dataType 非法")
    if payload is None:
        raise HTTPException(status_code=400, detail="payload 必填")
    payload_json = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(payload_json.encode("utf-8")) > BROWSER_SYNC_MAX_PAYLOAD:
        raise HTTPException(status_code=413, detail="payload 过大(>256KB)")
    if data_type == "history":
        payload_json = _browser_sync_truncate_history(payload_json)
    ts = m.now_ms()
    with closing(m.db()) as c:
        c.execute(
            "INSERT INTO browser_sync(user_id, device_id, data_type, payload, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(user_id, device_id, data_type) DO UPDATE SET "
            "payload=excluded.payload, updated_at=excluded.updated_at",
            (u["user_id"], device_id, data_type, payload_json, ts, ts),
        )
        c.commit()
    return {"ok": True, "updatedAt": ts}


@router.get("/api/browser/sync/pull")
def browser_sync_pull(
    device_id: str = "",
    since: int = 0,
    u: sqlite3.Row = Depends(_actor_dep),
) -> dict[str, Any]:
    m = _core()
    with closing(m.db()) as c:
        rows = c.execute(
            "SELECT device_id, data_type, payload, updated_at FROM browser_sync "
            "WHERE user_id = ? AND (? = 0 OR updated_at > ?) AND (? = '' OR device_id != ?) "
            "ORDER BY updated_at DESC",
            (u["user_id"], since, since, device_id, device_id),
        ).fetchall()
    items = [
        {"deviceId": r["device_id"], "dataType": r["data_type"],
         "payload": r["payload"], "updatedAt": r["updated_at"]}
        for r in rows
    ]
    return {"items": items, "serverTs": m.now_ms()}


BROWSER_SYNC_MAX_MERGE_ITEMS = 500


@router.post("/api/browser/sync/merge")
def browser_sync_merge(body: dict[str, Any], u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    m.rate_limit(f"bsync_merge:{u['user_id']}", 30, 60)
    device_id = str(body.get("deviceId", "")).strip()
    items = body.get("items") or []
    if not isinstance(items, list):
        raise HTTPException(status_code=400, detail="items 必须是数组")
    if len(items) > BROWSER_SYNC_MAX_MERGE_ITEMS:
        raise HTTPException(status_code=400, detail=f"items 数量超限(上限 {BROWSER_SYNC_MAX_MERGE_ITEMS})")
    ts = m.now_ms()
    applied = 0
    with closing(m.db()) as c:
        for it in items:
            if not isinstance(it, dict):
                continue
            dt = str(it.get("dataType", "")).strip()
            pl = it.get("payload")
            ua = int(it.get("updatedAt", 0) or 0)
            if not device_id or dt not in BROWSER_SYNC_DATA_TYPES or pl is None:
                continue
            pl_json = pl if isinstance(pl, str) else json.dumps(pl, ensure_ascii=False, separators=(",", ":"))
            if len(pl_json.encode("utf-8")) > BROWSER_SYNC_MAX_PAYLOAD:
                continue
            if dt == "history":
                pl_json = _browser_sync_truncate_history(pl_json)
            cur = c.execute(
                "SELECT updated_at FROM browser_sync WHERE user_id=? AND device_id=? AND data_type=?",
                (u["user_id"], device_id, dt),
            ).fetchone()
            existing_ua = int(cur["updated_at"]) if cur else 0
            if cur is None:
                c.execute(
                    "INSERT INTO browser_sync(user_id, device_id, data_type, payload, created_at, updated_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (u["user_id"], device_id, dt, pl_json, ts, ts),
                )
                applied += 1
            elif ua >= existing_ua:
                c.execute(
                    "UPDATE browser_sync SET payload=?, updated_at=? WHERE user_id=? AND device_id=? AND data_type=?",
                    (pl_json, ts, u["user_id"], device_id, dt),
                )
                applied += 1
        merged: dict[str, Any] = {}
        for dt in BROWSER_SYNC_DATA_TYPES:
            row = c.execute(
                "SELECT payload, updated_at FROM browser_sync WHERE user_id=? AND data_type=? "
                "ORDER BY updated_at DESC LIMIT 1",
                (u["user_id"], dt),
            ).fetchone()
            if row:
                merged[dt] = {"payload": row["payload"], "updatedAt": int(row["updated_at"])}
        c.commit()
    return {"ok": True, "applied": applied, "merged": merged, "serverTs": ts}


@router.get("/api/browser/sync/status")
def browser_sync_status(u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    types: dict[str, Any] = {}
    with closing(m.db()) as c:
        for dt in BROWSER_SYNC_DATA_TYPES:
            row = c.execute(
                "SELECT MAX(updated_at) AS last, COUNT(*) AS cnt FROM browser_sync WHERE user_id=? AND data_type=?",
                (u["user_id"], dt),
            ).fetchone()
            dev_rows = c.execute(
                "SELECT DISTINCT device_id FROM browser_sync WHERE user_id=? AND data_type=? ORDER BY updated_at DESC",
                (u["user_id"], dt),
            ).fetchall()
            types[dt] = {
                "lastSync": int(row["last"]) if row and row["last"] else 0,
                "devices": [r["device_id"] for r in dev_rows],
            }
    return {"types": types, "serverTs": m.now_ms()}


@router.post("/crash/report")
def crash_report(body: dict[str, Any], request: Request) -> dict[str, Any]:
    m = _core()
    if not isinstance(body, dict) or not body:
        raise HTTPException(status_code=400, detail="body required")
    raw_size = len(json.dumps(body, ensure_ascii=False).encode("utf-8"))
    if raw_size > CRASH_REPORT_MAX_BYTES:
        raise HTTPException(status_code=413, detail=f"body 过大(上限 {CRASH_REPORT_MAX_BYTES // 1024}KB)")

    ip = m.client_ip(request)
    m.rate_limit(f"crash:{ip}", 20, 3600)

    def _s(key: str, max_len: int = 256) -> str:
        v = body.get(key, "")
        return str(v)[:max_len] if v is not None else ""

    def _i(key: str) -> int:
        v = body.get(key, 0)
        try:
            return int(v)
        except (TypeError, ValueError):
            return 0

    stack_trace = _s("stackTrace", CRASH_STACK_TRACE_MAX_CHARS)

    with closing(m.db()) as c:
        c.execute(
            "INSERT INTO crash_reports(device_model, manufacturer, os_version, sdk_int, "
            "app_version, app_version_code, stack_trace, thread_name, available_mem_mb, "
            "total_mem_mb, occurred_at, client_ip, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                _s("deviceModel"), _s("manufacturer"), _s("osVersion"), _i("sdkInt"),
                _s("appVersion"), _i("appVersionCode"), stack_trace, _s("threadName"),
                _i("availableMemMb"), _i("totalMemMb"), _i("occurredAt"),
                ip, m.now_ms(),
            ),
        )
        c.commit()
    return {"ok": True}


@router.get("/invite/info")
def invite_info(u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    code = u["invite_code"]
    with closing(m.db()) as c:
        if not code:
            code = m._gen_invite_code(c)
            c.execute("UPDATE users SET invite_code = ? WHERE user_id = ?", (code, u["user_id"]))
            c.commit()
        invited = c.execute(
            "SELECT COUNT(*) AS n FROM users WHERE invited_by = ?", (u["user_id"],)
        ).fetchone()["n"]
    return {
        "code": code,
        "invitedCount": int(invited),
        "redeemed": bool(u["invited_by"]),
        "redeemerBonus": m.REFERRAL_REDEEMER_BONUS,
        "inviterBonus": m.REFERRAL_INVITER_BONUS,
    }


@router.post("/invite/redeem")
def invite_redeem(body: dict[str, Any], u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    m.rate_limit(f"invite_redeem:{u['user_id']}", 5, 600)
    code = str(body.get("code", "")).strip().upper()
    if not code:
        raise HTTPException(status_code=400, detail="请输入邀请码")
    with closing(m.db()) as c:
        c.execute("BEGIN IMMEDIATE")
        if m._user(c, u["user_id"])["invited_by"]:
            c.rollback()
            raise HTTPException(status_code=400, detail="你已使用过邀请码")
        inviter = c.execute("SELECT * FROM users WHERE invite_code = ?", (code,)).fetchone()
        if inviter is None:
            c.rollback()
            raise HTTPException(status_code=400, detail="邀请码无效")
        if inviter["user_id"] == u["user_id"]:
            c.rollback()
            raise HTTPException(status_code=400, detail="不能使用自己的邀请码")
        upd = c.execute(
            "UPDATE users SET invited_by = ? WHERE user_id = ? AND invited_by IS NULL",
            (inviter["user_id"], u["user_id"]),
        )
        if upd.rowcount == 0:
            c.rollback()
            raise HTTPException(status_code=400, detail="你已使用过邀请码")
        got = m._grant_free(
            c, u["user_id"], m.REFERRAL_REDEEMER_BONUS, source="invite_redeemer",
            detail=f"填写邀请码 {code}", ref_id=inviter["user_id"],
        )
        m._grant_free(
            c, inviter["user_id"], m.REFERRAL_INVITER_BONUS, source="invite_inviter",
            detail=f"邀请好友 {u['user_id']}", ref_id=u["user_id"],
        )
        c.commit()
        bal = m._user(c, u["user_id"])["credits"]
    return {"ok": True, "credits": got, "balance": bal}


@router.get("/config")
def app_config(request: Request) -> dict[str, Any]:
    env = (os.environ.get("SQUARE_BASE_URL") or "").strip()
    square = env if env else "https://ai.echo-age.com"
    out: dict[str, Any] = {"squareBaseUrl": square}
    universe = (os.environ.get("ECHO_UNIVERSE_BASE_URL") or "").strip()
    if universe:
        out["universeBaseUrl"] = universe
    return out
