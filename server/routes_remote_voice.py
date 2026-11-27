"""Remote device pairing/relay/site-proxy and real-time voice WebSocket/REST routes."""

from __future__ import annotations

import asyncio
import base64
import datetime
import hmac
import inspect
import json
import os
import re
import secrets
import sqlite3
from contextlib import closing
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, PlainTextResponse, Response

router = APIRouter()

_SITE_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{1,30}")
_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_SITE_REQUEST_TIMEOUT_S = 15.0
MAX_SITE_RESPONSE_B64 = 8 * 1024 * 1024
PAIR_CODE_MAX_ATTEMPTS = 5

_SITE_OFFLINE_HTML = (
    "<!doctype html><html lang=zh><meta charset=utf-8>"
    "<meta name=viewport content='width=device-width,initial-scale=1'>"
    "<title>主人不在线</title>"
    "<style>body{font-family:-apple-system,system-ui,sans-serif;background:#0b0f17;color:#e6e8ee;"
    "display:flex;min-height:100vh;margin:0;align-items:center;justify-content:center;text-align:center}"
    "div{max-width:20rem;padding:2rem}h1{font-size:1.3rem;margin:.5rem 0}p{opacity:.7;line-height:1.6}</style>"
    "<div><h1>📴 主人的手机暂时离线</h1><p>这个个人网页托管在主人手机上,现在连不上。"
    "稍后再来看看吧。</p></div></html>"
)
_SITE_NOTFOUND_HTML = (
    "<!doctype html><html lang=zh><meta charset=utf-8>"
    "<meta name=viewport content='width=device-width,initial-scale=1'>"
    "<title>站点不存在</title>"
    "<style>body{font-family:-apple-system,system-ui,sans-serif;background:#0b0f17;color:#e6e8ee;"
    "display:flex;min-height:100vh;margin:0;align-items:center;justify-content:center;text-align:center}"
    "div{max-width:20rem;padding:2rem}h1{font-size:1.3rem;margin:.5rem 0}p{opacity:.7;line-height:1.6}</style>"
    "<div><h1>🔍 站点不存在</h1><p>这个短链还没有绑定任何个人网页。</p></div></html>"
)
_SITE_PAGE_CSP = (
    "sandbox allow-scripts allow-forms; "
    "default-src 'self'; img-src 'self' data: https:; media-src 'self' data: https:; "
    "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; "
    "base-uri 'none'; form-action 'none'"
)
_SITE_CSP = _SITE_PAGE_CSP

VOICE_TOOLS: list[dict[str, Any]] = [
    {"type": "function", "name": "get_credit_balance",
     "description": "查询当前用户的积分余额(可用积分总数)。用户问『我还有多少积分/余额』时调用。",
     "parameters": {"type": "object", "properties": {}, "required": []}},
    {"type": "function", "name": "get_membership_status",
     "description": "查询当前用户的会员状态与到期时间。用户问『我是会员吗/会员还有多久到期』时调用。",
     "parameters": {"type": "object", "properties": {}, "required": []}},
    {"type": "function", "name": "get_voice_quota",
     "description": "查询当前用户今日剩余免费语音分钟与每分钟计费。问『还能语音多久/语音怎么收费』时调用。",
     "parameters": {"type": "object", "properties": {}, "required": []}},
]
_VOICE_TOOL_NAMES = {t["name"] for t in VOICE_TOOLS}

_VOICE_BASE_INSTRUCTIONS = (
    "你是「章鱼」App 的智能语音助手,用简体中文、口语化、简洁地回答。"
    "涉及用户的积分余额、会员状态、语音额度时,必须调用对应工具查询真实数据,不要编造。"
    "需要打开网页或看手机电量时,调用相应设备工具。"
)

VOICE_TOOL_TIMEOUT_S = 15
VOICE_CLIENT_TOOLS: list[dict[str, Any]] = [
    {"type": "function", "name": "open_url",
     "description": "在用户手机上打开一个网址。用户说『打开某网站/帮我打开 xxx』时调用,url 用完整 https 链接。",
     "parameters": {"type": "object", "properties": {
         "url": {"type": "string", "description": "要打开的完整网址,如 https://www.baidu.com"}},
         "required": ["url"]}},
    {"type": "function", "name": "get_battery_level",
     "description": "查询用户手机当前电量百分比。用户问『我手机还有多少电/电量多少』时调用。",
     "parameters": {"type": "object", "properties": {}, "required": []}},
]
_VOICE_CLIENT_TOOL_NAMES = {t["name"] for t in VOICE_CLIENT_TOOLS}


from app import actor as _actor_dep

def _core() -> Any:
    import app as _m

    return _m


@router.post("/remote/pair/start")
def remote_pair_start(
    request: Request,
    body: dict[str, Any] = None,
    u: sqlite3.Row = Depends(_actor_dep),
) -> dict[str, Any]:
    m = _core()
    m.rate_limit(f"pair_start:{u['user_id']}", 15, 60)
    m.rate_limit(f"pair_start_ip:{m.client_ip(request)}", 30, 60)
    device_name = str((body or {}).get("deviceName", "")).strip()[:64]
    ttl_ms = 5 * 60 * 1000
    ts = m.now_ms()
    with closing(m.db()) as c:
        c.execute("BEGIN IMMEDIATE")
        code = m._new_pair_code(c)
        c.execute(
            "INSERT INTO remote_pair_codes(code, user_id, device_name, expires_at, created_at, failed_attempts) "
            "VALUES(?,?,?,?,?,0)",
            (code, u["user_id"], device_name, ts + ttl_ms, ts),
        )
        c.commit()
    return {"code": code, "ttlSeconds": ttl_ms // 1000}


@router.post("/remote/pair/claim")
def remote_pair_claim(
    body: dict[str, Any],
    request: Request,
    u: sqlite3.Row = Depends(_actor_dep),
) -> dict[str, Any]:
    m = _core()
    m.rate_limit(f"pair_claim:{u['user_id']}", 10, 60)
    m.rate_limit(f"pair_claim_ip:{m.client_ip(request)}", 20, 60)
    code = str(body.get("code", "")).strip()
    device_name = str(body.get("deviceName", "")).strip()[:64] or "Octopus Mobile"
    if not re.fullmatch(r"\d{6,9}", code):
        raise HTTPException(status_code=400, detail="配对码格式不正确")
    raw_device_id = str(body.get("deviceId", "")).strip()
    if raw_device_id and not _DEVICE_ID_RE.fullmatch(raw_device_id):
        raise HTTPException(status_code=400, detail="deviceId 格式非法")
    device_id = raw_device_id or ("d_" + secrets.token_hex(8))
    secret = "rt_" + secrets.token_urlsafe(32)
    ts = m.now_ms()
    with closing(m.db()) as c:
        c.execute("BEGIN IMMEDIATE")
        rec = c.execute("SELECT * FROM remote_pair_codes WHERE code = ?", (code,)).fetchone()
        if rec is None or rec["expires_at"] < ts or rec["claimed_device_id"]:
            c.execute(
                "UPDATE remote_pair_codes SET failed_attempts = failed_attempts + 1 "
                "WHERE user_id = ? AND claimed_device_id = ''",
                (u["user_id"],),
            )
            c.execute(
                "DELETE FROM remote_pair_codes WHERE user_id = ? AND claimed_device_id = '' AND failed_attempts >= ?",
                (u["user_id"], PAIR_CODE_MAX_ATTEMPTS),
            )
            c.commit()
            raise HTTPException(status_code=400, detail="配对码无效或已过期")
        if rec["user_id"] != u["user_id"]:
            c.execute(
                "UPDATE remote_pair_codes SET failed_attempts = failed_attempts + 1 WHERE code = ?",
                (code,),
            )
            c.execute(
                "DELETE FROM remote_pair_codes WHERE code = ? AND failed_attempts >= ?",
                (code, PAIR_CODE_MAX_ATTEMPTS),
            )
            c.commit()
            raise HTTPException(status_code=403, detail="配对码不属于当前账号")
        existing = c.execute("SELECT user_id FROM remote_devices WHERE device_id = ?", (device_id,)).fetchone()
        if existing and existing["user_id"] != u["user_id"]:
            c.rollback()
            raise HTTPException(status_code=409, detail="该设备已绑定到其他账号,无法夺取所有权")
        c.execute(
            "INSERT INTO remote_devices(device_id, user_id, device_name, token_hash, created_at, last_seen, revoked) "
            "VALUES(?,?,?,?,?,?,0) "
            "ON CONFLICT(device_id) DO UPDATE SET device_name=excluded.device_name, "
            "token_hash=excluded.token_hash, last_seen=excluded.last_seen, revoked=0",
            (device_id, u["user_id"], device_name, m._remote_secret_hash(secret), ts, ts),
        )
        c.execute("UPDATE remote_pair_codes SET claimed_device_id = ? WHERE code = ?", (device_id, code))
        c.commit()
    return {"deviceId": device_id, "deviceToken": secret, "deviceName": device_name}


@router.get("/remote/devices")
async def remote_devices(u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    with closing(m.db()) as c:
        rows = c.execute(
            "SELECT device_id, device_name, created_at, last_seen, revoked FROM remote_devices "
            "WHERE user_id = ? ORDER BY last_seen DESC",
            (u["user_id"],),
        ).fetchall()
    items = []
    for r in rows:
        online = (not r["revoked"]) and await m.remote_hub.is_online(r["device_id"])
        lan_info = await m.remote_hub.device_info(r["device_id"]) if online else {}
        items.append({
            "deviceId": r["device_id"],
            "deviceName": r["device_name"],
            "createdAt": r["created_at"],
            "lastSeen": r["last_seen"],
            "revoked": bool(r["revoked"]),
            "online": online,
            "lanBaseUrl": lan_info.get("lanBaseUrl", ""),
            "lanAuthToken": lan_info.get("lanAuthToken", ""),
            "lanConsoleUrl": lan_info.get("lanConsoleUrl", ""),
            "directControlAvailable": bool(lan_info.get("lanConsoleUrl")),
        })
    return {"items": items}


@router.post("/remote/devices/{device_id}/revoke")
async def remote_device_revoke(device_id: str, u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    with closing(m.db()) as c:
        cur = c.execute(
            "UPDATE remote_devices SET revoked = 1 WHERE device_id = ? AND user_id = ?",
            (device_id, u["user_id"]),
        )
        c.commit()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="设备不存在")
    await m.remote_hub.send_to_device(device_id, {"type": "revoked"})
    await m.remote_hub.close_device(device_id, reason="revoked")
    return {"ok": True}


def _site_public_url(slug: str) -> str:
    base = os.environ.get("PUBLIC_BASE_URL", "https://api.octoapk.com").rstrip("/")
    return f"{base}/u/{slug}/"


def _load_site(slug: str) -> sqlite3.Row | None:
    with closing(_core().db()) as c:
        return c.execute("SELECT * FROM remote_sites WHERE slug = ?", (slug,)).fetchone()


@router.post("/remote/sites/bind")
def remote_site_bind(body: dict[str, Any], u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    m.rate_limit(f"site_bind:{u['user_id']}", 30, 60)
    slug = str(body.get("slug", "")).strip().lower()
    device_id = str(body.get("deviceId", "")).strip()
    if not _SITE_SLUG_RE.fullmatch(slug):
        raise HTTPException(status_code=400, detail="短链仅限小写字母/数字/连字符,2-31 位且以字母或数字开头")
    ts = m.now_ms()
    with closing(m.db()) as c:
        dev = c.execute("SELECT user_id FROM remote_devices WHERE device_id = ?", (device_id,)).fetchone()
        if dev is None or dev["user_id"] != u["user_id"]:
            raise HTTPException(status_code=404, detail="设备不存在或不属于当前账号")
        existing = c.execute("SELECT user_id FROM remote_sites WHERE slug = ?", (slug,)).fetchone()
        if existing and existing["user_id"] != u["user_id"]:
            raise HTTPException(status_code=409, detail="该短链已被占用")
        c.execute(
            "INSERT INTO remote_sites(slug, user_id, device_id, created_at, updated_at, disabled) "
            "VALUES(?,?,?,?,?,0) "
            "ON CONFLICT(slug) DO UPDATE SET device_id=excluded.device_id, "
            "updated_at=excluded.updated_at, disabled=0",
            (slug, u["user_id"], device_id, ts, ts),
        )
        c.commit()
    return {"slug": slug, "deviceId": device_id, "publicUrl": _site_public_url(slug)}


@router.get("/remote/sites")
def remote_sites_list(u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    with closing(_core().db()) as c:
        rows = c.execute(
            "SELECT slug, device_id, created_at, updated_at, disabled FROM remote_sites "
            "WHERE user_id = ? ORDER BY updated_at DESC",
            (u["user_id"],),
        ).fetchall()
    return {
        "items": [{
            "slug": r["slug"],
            "deviceId": r["device_id"],
            "createdAt": r["created_at"],
            "updatedAt": r["updated_at"],
            "disabled": bool(r["disabled"]),
            "publicUrl": _site_public_url(r["slug"]),
        } for r in rows]
    }


@router.post("/remote/sites/{slug}/unbind")
def remote_site_unbind(slug: str, u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    with closing(_core().db()) as c:
        cur = c.execute(
            "DELETE FROM remote_sites WHERE slug = ? AND user_id = ?",
            (slug.strip().lower(), u["user_id"]),
        )
        c.commit()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="短链不存在")
    return {"ok": True}


@router.api_route("/u/{slug}", methods=["GET", "HEAD"], include_in_schema=False)
@router.api_route("/u/{slug}/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
async def public_site(slug: str, request: Request, path: str = "") -> Response:
    m = _core()
    binding = _load_site(slug.strip().lower())
    if binding is None or binding["disabled"]:
        return HTMLResponse(_SITE_NOTFOUND_HTML, status_code=404)
    if ".." in path or "\\" in path:
        return PlainTextResponse("非法路径", status_code=400)
    device_id = binding["device_id"]
    if not await m.remote_hub.is_online(device_id):
        return HTMLResponse(_SITE_OFFLINE_HTML, status_code=503)

    req_id = secrets.token_hex(12)
    fut = await m.remote_hub.open_http_request(req_id, device_id=device_id)
    sent = await m.remote_hub.send_to_device(device_id, {
        "type": "http",
        "id": req_id,
        "method": request.method,
        "path": path or "index.html",
    })
    if not sent:
        await m.remote_hub.cancel_http_request(req_id)
        return HTMLResponse(_SITE_OFFLINE_HTML, status_code=503)
    try:
        reply = await asyncio.wait_for(fut, timeout=_SITE_REQUEST_TIMEOUT_S)
    except asyncio.TimeoutError:
        await m.remote_hub.cancel_http_request(req_id)
        return PlainTextResponse("设备响应超时", status_code=504)

    status = int(reply.get("status", 200) or 200)
    body = b""
    b64 = reply.get("bodyB64")
    if b64:
        if not isinstance(b64, str) or len(b64) > MAX_SITE_RESPONSE_B64:
            return PlainTextResponse("站点响应体过大", status_code=502)
        try:
            body = base64.b64decode(b64)
        except Exception:
            body = b""
    media = str(reply.get("contentType") or "application/octet-stream")
    if request.method == "HEAD":
        body = b""
    return Response(content=body, status_code=status, media_type=media, headers={
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": _SITE_PAGE_CSP,
        "Referrer-Policy": "no-referrer",
    })


@router.get("/remote/console", response_class=HTMLResponse)
@router.get("/remote/console/", response_class=HTMLResponse)
def remote_console_page() -> HTMLResponse:
    return HTMLResponse(_core().REMOTE_CONSOLE_HTML, headers={
        "X-Robots-Tag": "noindex",
        "Content-Security-Policy": ("default-src 'self'; img-src 'self' data:; "
                                    "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                                    "connect-src 'self' ws: wss:; base-uri 'none'; form-action 'none'"),
    })


def _load_remote_device(device_id: str) -> sqlite3.Row | None:
    with closing(_core().db()) as c:
        return c.execute("SELECT * FROM remote_devices WHERE device_id = ?", (device_id,)).fetchone()


def _remote_link_authorized(device_id: str, user_id: str = "", token_hash: str = "") -> bool:
    with closing(_core().db()) as c:
        row = c.execute(
            "SELECT d.user_id, d.revoked, d.token_hash, u.banned FROM remote_devices d "
            "LEFT JOIN users u ON u.user_id = d.user_id WHERE d.device_id = ?",
            (device_id,),
        ).fetchone()
    if row is None or row["revoked"] or row["banned"] is None or row["banned"]:
        return False
    if user_id and row["user_id"] != user_id:
        return False
    if token_hash and not hmac.compare_digest(row["token_hash"] or "", token_hash):
        return False
    return True


async def _remote_close_user(user_id: str) -> None:
    m = _core()
    with closing(m.db()) as c:
        rows = c.execute("SELECT device_id FROM remote_devices WHERE user_id = ?", (user_id,)).fetchall()
    for r in rows:
        await m.remote_hub.close_device(r["device_id"], reason="account disabled")


def _ws_bearer_token(ws: WebSocket, query_token: str = "") -> str:
    auth_header = (ws.headers.get("authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        candidate = auth_header[7:].strip()
        if candidate:
            return candidate
    return query_token


def _touch_remote_device_last_seen(device_id: str) -> None:
    m = _core()
    with closing(m.db()) as c:
        c.execute("UPDATE remote_devices SET last_seen = ? WHERE device_id = ?", (m.now_ms(), device_id))
        c.commit()


@router.websocket("/remote/device/ws")
async def remote_device_ws(ws: WebSocket, device_id: str = "", device_token: str = "") -> None:
    m = _core()
    await ws.accept()
    resolved_token = _ws_bearer_token(ws, device_token)
    row = await m._run_sync(_load_remote_device, device_id)
    if row is None or row["revoked"] or not hmac.compare_digest(row["token_hash"], m._remote_secret_hash(resolved_token)):
        await ws.close(code=4003, reason="device auth failed")
        return
    token_hash = row["token_hash"]
    if not await m._run_sync(lambda: _remote_link_authorized(device_id, token_hash=token_hash)):
        await ws.close(code=4003, reason="device auth failed")
        return
    await m._run_sync(_touch_remote_device_last_seen, device_id)
    await m.remote_hub.attach_device(device_id, ws)
    await ws.send_json({"type": "hello", "deviceId": device_id})
    try:
        while True:
            msg = await ws.receive_json()
            if isinstance(msg, dict):
                if not await m._run_sync(lambda: _remote_link_authorized(device_id, token_hash=token_hash)):
                    try:
                        await ws.close(code=4003, reason="device no longer authorized")
                    except Exception:
                        pass
                    if not await m._run_sync(_remote_link_authorized, device_id):
                        await m.remote_hub.close_device(device_id, reason="revoked")
                    break
                msg.setdefault("deviceId", device_id)
                if msg.get("type") == "device_info":
                    await m.remote_hub.update_device_info(device_id, msg)
                elif msg.get("type") == "http_response":
                    await m.remote_hub.resolve_http_response(str(msg.get("id", "")), msg, device_id=device_id)
                else:
                    await m.remote_hub.send_to_consoles(device_id, msg)
    except WebSocketDisconnect:
        pass
    finally:
        await m.remote_hub.detach_device(device_id, ws)
        await m._run_sync(_touch_remote_device_last_seen, device_id)


@router.websocket("/remote/console/ws")
async def remote_console_ws(ws: WebSocket, device_id: str = "", token: str = "") -> None:
    m = _core()
    origin = ws.headers.get("origin", "")
    if origin and not m._is_allowed_origin(origin):
        await ws.accept()
        await ws.close(code=4003, reason="origin not allowed")
        return
    await ws.accept()
    resolved_token = _ws_bearer_token(ws, token)
    u = await m._run_sync(m.user_from_bearer_token, resolved_token)
    row = await m._run_sync(_load_remote_device, device_id)
    if u is None or row is None or row["user_id"] != u["user_id"] or row["revoked"]:
        await ws.close(code=4003, reason="console auth failed")
        return
    online = await m.remote_hub.attach_console(device_id, ws)
    await ws.send_json({
        "type": "device_status",
        "deviceId": device_id,
        "online": online,
        **(await m.remote_hub.device_info(device_id) if online else {}),
    })
    try:
        while True:
            msg = await ws.receive_json()
            if not isinstance(msg, dict):
                continue
            still_authorized = await m._run_sync(
                lambda: _remote_link_authorized(device_id, user_id=u["user_id"])
            )
            if m._claims_user_id(resolved_token) != u["user_id"] or not still_authorized:
                try:
                    await ws.close(code=4003, reason="console no longer authorized")
                except Exception:
                    pass
                if not await m._run_sync(_remote_link_authorized, device_id):
                    await m.remote_hub.close_device(device_id, reason="revoked")
                break
            msg.setdefault("from", "console")
            ok = await m.remote_hub.send_to_device(device_id, msg)
            if not ok:
                await ws.send_json({"type": "error", "id": msg.get("id"), "message": "设备不在线"})
    except WebSocketDisconnect:
        pass
    finally:
        await m.remote_hub.detach_console(device_id, ws)


def _utc_day_start_ms() -> int:
    now = datetime.datetime.now(datetime.timezone.utc)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(midnight.timestamp() * 1000)


def _voice_free_used_today(c: sqlite3.Connection, user_id: str) -> int:
    row = c.execute(
        "SELECT COALESCE(SUM(free_minutes),0) AS n FROM voice_sessions "
        "WHERE user_id=? AND started_ms>=?",
        (user_id, _utc_day_start_ms()),
    ).fetchone()
    return int((row["n"] if row else 0) or 0)


class _VoiceMeter:
    """一次语音通话的计费状态机。charge_minute() 在通话开始与每个整分钟边界调用一次。"""

    def __init__(self, user_id: str, is_member: bool, sid: str) -> None:
        m = _core()
        self.user_id = user_id
        self.sid = sid
        self.per_min = max(0, int(m.get_config("voice_credits_per_min", 5)))
        self.max_min = max(1, int(m.get_config("voice_max_session_min", 30)))
        allowance = int(m.get_config(
            "voice_free_min_member" if is_member else "voice_free_min_guest",
            10 if is_member else 1,
        ))
        with closing(m.db()) as c:
            used = _voice_free_used_today(c, user_id)
        self.free_remaining = max(0, allowance - used)
        self.charged = 0
        self.free_used = 0
        self.paid_used = 0
        self.credits = 0

    def charge_minute(self) -> "tuple[bool, str]":
        m = _core()
        if self.charged >= self.max_min:
            return False, "session_limit"
        if self.free_remaining > 0:
            self.free_remaining -= 1
            self.free_used += 1
            self.charged += 1
            return True, "free"
        if self.per_min <= 0:
            self.charged += 1
            return True, "free"
        if m._reserve_usage_credits(self.user_id, self.per_min, ref_id=self.sid) is None:
            return False, "insufficient_credits"
        self.paid_used += 1
        self.credits += self.per_min
        self.charged += 1
        return True, "paid"


async def _open_upstream_voice_ws(model: str) -> Any:
    import websockets

    m = _core()
    url = f"{m.VOICE_REALTIME_URL}?model={model}"
    hdr = {"Authorization": "Bearer " + m.QWEN_API_KEY, "OpenAI-Beta": "realtime=v1"}
    try:
        return await websockets.connect(url, additional_headers=hdr, max_size=None)
    except TypeError:
        return await websockets.connect(url, extra_headers=hdr, max_size=None)


def _voice_finish(sid: str, meter: "_VoiceMeter", reason: str) -> None:
    m = _core()
    with closing(m.db()) as c:
        c.execute(
            "UPDATE voice_sessions SET ended_ms=?, minutes=?, free_minutes=?, "
            "paid_minutes=?, credits=?, end_reason=? WHERE id=?",
            (m.now_ms(), meter.charged, meter.free_used, meter.paid_used, meter.credits, reason, sid),
        )
        c.commit()


def _voice_origin_ok(ws: WebSocket, origin: str) -> bool:
    if _core()._is_allowed_origin(origin):
        return True
    from urllib.parse import urlparse

    host = ws.headers.get("host", "").lower()
    try:
        return bool(host) and urlparse(origin).netloc.lower() == host
    except ValueError:
        return False


async def _voice_reject(ws: WebSocket, code: str, message: str, close_code: int) -> None:
    try:
        await ws.send_json({"type": "error", "error": {"code": code, "message": message}})
    except Exception:
        pass
    await ws.close(code=close_code, reason=code)


def _execute_voice_tool(name: str, user_id: str) -> dict[str, Any]:
    m = _core()
    now = m.now_ms()
    with closing(m.db()) as c:
        row = c.execute("SELECT member_expire_at FROM users WHERE user_id=?", (user_id,)).fetchone()
        member_exp = int(row["member_expire_at"]) if row else 0
        is_member = member_exp > now
        if name == "get_credit_balance":
            return {"balance": m._total_available(c, user_id)}
        if name == "get_membership_status":
            days = max(0, (member_exp - now) // (24 * 3600 * 1000)) if is_member else 0
            return {"active": is_member, "remaining_days": int(days)}
        if name == "get_voice_quota":
            allowance = int(m.get_config(
                "voice_free_min_member" if is_member else "voice_free_min_guest",
                10 if is_member else 1,
            ))
            used = _voice_free_used_today(c, user_id)
            return {
                "free_minutes_remaining": max(0, allowance - used),
                "credits_per_min": int(m.get_config("voice_credits_per_min", 5)),
            }
    return {"error": "unknown_tool"}


def _voice_session_config(user_id: str) -> "tuple[str, str]":
    m = _core()
    voice, persona = m.VOICE_REALTIME_VOICE, ""
    with closing(m.db()) as c:
        row = c.execute(
            "SELECT voice, persona, cloned_voice FROM voice_prefs WHERE user_id=?", (user_id,)
        ).fetchone()
    if row:
        pv = (row["voice"] or "").strip()
        cloned = (row["cloned_voice"] or "").strip()
        if pv == "cloned" and cloned:
            voice = cloned
        elif pv in m.VOICE_PRESET_VOICES:
            voice = pv
        persona = (row["persona"] or "").strip()
    instructions = (persona + "\n" + _VOICE_BASE_INSTRUCTIONS) if persona else _VOICE_BASE_INSTRUCTIONS
    return voice, instructions


async def _handle_voice_tool_call(ev: dict[str, Any], upstream: Any, client_ws: WebSocket, user_id: str) -> None:
    m = _core()
    name = str(ev.get("name") or "")
    call_id = str(ev.get("call_id") or "")
    output = m._execute_voice_tool(name, user_id) if name in _VOICE_TOOL_NAMES else {"error": "unsupported_tool"}
    try:
        await client_ws.send_json({"type": "voice.tool", "name": name})
    except Exception:
        pass
    await upstream.send(json.dumps({"type": "conversation.item.create", "item": {
        "type": "function_call_output", "call_id": call_id,
        "output": json.dumps(output, ensure_ascii=False),
    }}))
    await upstream.send(json.dumps({"type": "response.create"}))


async def _relay_client_tool(
    ev: dict[str, Any],
    upstream: Any,
    client_ws: WebSocket,
    pending: dict[str, "asyncio.Future[Any]"],
) -> None:
    m = _core()
    name = str(ev.get("name") or "")
    call_id = str(ev.get("call_id") or "")
    args = ev.get("arguments") or "{}"
    fut: "asyncio.Future[Any]" = asyncio.get_running_loop().create_future()
    pending[call_id] = fut
    try:
        await client_ws.send_json({"type": "voice.tool_call", "name": name, "callId": call_id, "arguments": args})
        result: Any = await asyncio.wait_for(fut, timeout=m.VOICE_TOOL_TIMEOUT_S)
    except asyncio.TimeoutError:
        result = {"error": "client_timeout"}
    except Exception:
        result = {"error": "relay_failed"}
    finally:
        pending.pop(call_id, None)
    await upstream.send(json.dumps({"type": "conversation.item.create", "item": {
        "type": "function_call_output", "call_id": call_id,
        "output": json.dumps(result if result is not None else {"ok": True}, ensure_ascii=False),
    }}))
    await upstream.send(json.dumps({"type": "response.create"}))


async def _voice_relay(client_ws: WebSocket, upstream: Any, meter: "_VoiceMeter") -> str:
    m = _core()
    stop = asyncio.Event()
    reason = {"v": "client_closed"}
    pending_tools: dict[str, "asyncio.Future[Any]"] = {}

    async def dispatch_tool_call(ev: dict[str, Any]) -> None:
        if str(ev.get("name") or "") in _VOICE_CLIENT_TOOL_NAMES:
            await m._relay_client_tool(ev, upstream, client_ws, pending_tools)
        else:
            await m._handle_voice_tool_call(ev, upstream, client_ws, meter.user_id)

    async def pump_client_to_upstream() -> None:
        try:
            while not stop.is_set():
                text = await client_ws.receive_text()
                try:
                    parsed = json.loads(text)
                except (ValueError, TypeError):
                    parsed = None
                if isinstance(parsed, dict):
                    msg_type = str(parsed.get("type") or "").strip()
                    if msg_type == "voice.tool_result":
                        fut = pending_tools.get(str(parsed.get("callId") or ""))
                        if fut is not None and not fut.done():
                            fut.set_result(parsed.get("result"))
                        continue
                    if msg_type == "session.update":
                        continue
                elif "session.update" in text:
                    continue
                await upstream.send(text)
        except WebSocketDisconnect:
            reason["v"] = "client_closed"
        except Exception:
            reason["v"] = "relay_error"
        finally:
            stop.set()

    async def pump_upstream_to_client() -> None:
        try:
            while not stop.is_set():
                msg = await upstream.recv()
                text = msg if isinstance(msg, str) else msg.decode("utf-8", "ignore")
                await client_ws.send_text(text)
                if '"response.function_call_arguments.done"' in text:
                    try:
                        ev = json.loads(text)
                    except (ValueError, TypeError):
                        ev = None
                    if isinstance(ev, dict) and ev.get("type") == "response.function_call_arguments.done":
                        await dispatch_tool_call(ev)
        except Exception:
            reason["v"] = "upstream_closed"
        finally:
            stop.set()

    async def meter_loop() -> None:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=60)
                return
            except asyncio.TimeoutError:
                ok, mode = meter.charge_minute()
                if not ok:
                    reason["v"] = mode
                    try:
                        await client_ws.send_json({"type": "voice.ended", "reason": mode})
                    except Exception:
                        pass
                    stop.set()
                    return
                try:
                    await client_ws.send_json({
                        "type": "voice.tick", "minute": meter.charged,
                        "billedMode": mode, "creditsSpent": meter.credits,
                    })
                except Exception:
                    pass

    tasks = [asyncio.create_task(co()) for co in (pump_client_to_upstream, pump_upstream_to_client, meter_loop)]
    await stop.wait()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    return reason["v"]


@router.websocket("/voice/realtime")
async def voice_realtime_ws(ws: WebSocket, token: str = "", model: str = "") -> None:
    m = _core()
    origin = ws.headers.get("origin", "")
    if origin and not m._voice_origin_ok(ws, origin):
        await ws.accept()
        await ws.close(code=4403, reason="origin not allowed")
        return
    await ws.accept()
    u = m.user_from_bearer_token(token)
    if u is None:
        await ws.close(code=4001, reason="auth failed")
        return
    if not m.QWEN_API_KEY:
        await _voice_reject(ws, "voice_unavailable", "语音服务未配置", 4501)
        return
    model = model if model in m.VOICE_ALLOWED_MODELS else m.VOICE_REALTIME_MODEL
    is_member = u["member_expire_at"] > m.now_ms()
    sid = "vs_" + secrets.token_urlsafe(12)
    meter = m._VoiceMeter(u["user_id"], is_member, sid)
    ok, mode = meter.charge_minute()
    if not ok:
        await _voice_reject(ws, "insufficient_credits", "语音额度不足,请充值或购买会员", 4402)
        return
    with closing(m.db()) as c:
        c.execute(
            "INSERT INTO voice_sessions(id, user_id, model, started_ms) VALUES(?,?,?,?)",
            (sid, u["user_id"], model, m.now_ms()),
        )
        c.commit()
    await ws.send_json({
        "type": "voice.session", "sessionId": sid, "model": model,
        "billedMode": mode, "maxMinutes": meter.max_min, "perMinCredits": meter.per_min,
    })
    try:
        upstream = await m._open_upstream_voice_ws(model)
    except Exception:
        _voice_finish(sid, meter, "upstream_failed")
        await _voice_reject(ws, "upstream_failed", "语音上游连接失败,请稍后重试", 4502)
        return
    _pref_voice, _pref_instructions = m._voice_session_config(u["user_id"])
    try:
        await upstream.send(json.dumps({"type": "session.update", "session": {
            "modalities": ["text", "audio"], "voice": _pref_voice,
            "instructions": _pref_instructions,
            "input_audio_format": "pcm16", "output_audio_format": "pcm16",
            "turn_detection": {"type": "server_vad"},
            "input_audio_transcription": {"model": "gummy-realtime-v1"},
            "tools": m.VOICE_TOOLS + m.VOICE_CLIENT_TOOLS, "tool_choice": "auto",
        }}))
    except Exception:
        pass
    reason = "client_closed"
    try:
        reason = await _voice_relay(ws, upstream, meter)
    finally:
        try:
            await upstream.close()
        except Exception:
            pass
        _voice_finish(sid, meter, reason)
        try:
            await ws.close()
        except Exception:
            pass


@router.get("/voice/demo", response_class=HTMLResponse)
@router.get("/voice/demo/", response_class=HTMLResponse)
def voice_demo_page() -> HTMLResponse:
    return HTMLResponse(_core().VOICE_DEMO_HTML, headers={
        "X-Robots-Tag": "noindex",
        "Permissions-Policy": "microphone=(self)",
        "Content-Security-Policy": ("default-src 'self'; img-src 'self' data:; "
                                    "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                                    "connect-src 'self' ws: wss:; media-src 'self' blob:; "
                                    "base-uri 'none'; form-action 'none'"),
    })


@router.get("/voice/prefs")
def voice_prefs_get(u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    with closing(m.db()) as c:
        row = c.execute(
            "SELECT voice, persona, cloned_voice FROM voice_prefs WHERE user_id=?", (u["user_id"],)
        ).fetchone()
    return {
        "voice": (row["voice"] if row else "") or m.VOICE_REALTIME_VOICE,
        "persona": (row["persona"] if row else "") or "",
        "presets": sorted(m.VOICE_PRESET_VOICES),
        "hasCloned": bool(row and (row["cloned_voice"] or "").strip()),
        "default": m.VOICE_REALTIME_VOICE,
    }


@router.post("/voice/prefs")
def voice_prefs_set(body: dict[str, Any], u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    voice = str(body.get("voice", "")).strip()
    persona = str(body.get("persona", "")).strip()[:500]
    if voice and voice != "cloned" and voice not in m.VOICE_PRESET_VOICES:
        raise HTTPException(status_code=400, detail="不支持的音色")
    with closing(m.db()) as c:
        if voice == "cloned":
            has = c.execute("SELECT cloned_voice FROM voice_prefs WHERE user_id=?", (u["user_id"],)).fetchone()
            if not (has and (has["cloned_voice"] or "").strip()):
                raise HTTPException(status_code=400, detail="你还没有复刻音色")
        c.execute(
            "INSERT INTO voice_prefs(user_id, voice, persona, updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET voice=excluded.voice, persona=excluded.persona, "
            "updated_at=excluded.updated_at",
            (u["user_id"], voice, persona, m.now_ms()),
        )
        c.commit()
    return {"ok": True, "voice": voice or m.VOICE_REALTIME_VOICE, "persona": persona}


async def _enroll_voice_id(user_id: str, data_uri: str) -> str:
    m = _core()
    if not m.QWEN_API_KEY or not m.QWEN_BASE_URL:
        return ""
    import httpx

    host = m.QWEN_BASE_URL.replace("https://", "").replace("http://", "").split("/")[0]
    url = f"https://{host}/api/v1/services/audio/tts/customization"
    name = "oct" + re.sub(r"[^a-zA-Z0-9]", "", user_id)[-10:]
    body = {"model": "qwen-voice-enrollment", "input": {
        "action": "create", "target_model": m.VOICE_ENROLL_TARGET,
        "preferred_name": name or "octuser", "audio": {"data": data_uri}}}
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            r = await client.post(url, json=body, headers={
                "Authorization": "Bearer " + m.QWEN_API_KEY, "Content-Type": "application/json"})
        return str(((r.json().get("output") or {}).get("voice")) or "")
    except Exception:
        return ""


def _save_cloned_voice(user_id: str, voice_id: str) -> None:
    m = _core()
    with closing(m.db()) as c:
        c.execute(
            "INSERT INTO voice_prefs(user_id, voice, cloned_voice, updated_at) VALUES(?, 'cloned', ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET cloned_voice=excluded.cloned_voice, "
            "voice='cloned', updated_at=excluded.updated_at",
            (user_id, voice_id, m.now_ms()),
        )
        c.commit()


@router.post("/voice/clone")
async def voice_clone(
    body: dict[str, Any],
    request: Request,
    u: sqlite3.Row = Depends(_actor_dep),
) -> dict[str, Any]:
    m = _core()
    m.rate_limit(f"voice_clone:{u['user_id']}", 5, 60)
    m.rate_limit(f"voice_clone_ip:{m.client_ip(request)}", 10, 60)
    audio = str(body.get("audio", "")).strip()
    if not audio:
        raise HTTPException(status_code=400, detail="缺少音频样本")
    if len(audio) > 14_000_000:
        raise HTTPException(status_code=413, detail="音频过大(≤10MB)")
    data_uri = audio if audio.startswith("data:") else "data:audio/wav;base64," + audio
    enroll_res = m._enroll_voice_id(u["user_id"], data_uri)
    voice_id = (await enroll_res) if inspect.isawaitable(enroll_res) else enroll_res
    if not voice_id:
        raise HTTPException(status_code=502, detail="声音复刻失败,请换一段更清晰的录音重试")
    await m._run_sync(_save_cloned_voice, u["user_id"], voice_id)
    return {"ok": True, "voiceId": voice_id}


@router.get("/voice/quota")
def voice_quota(u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    is_member = u["member_expire_at"] > m.now_ms()
    per_min = max(0, int(m.get_config("voice_credits_per_min", 5)))
    max_min = max(1, int(m.get_config("voice_max_session_min", 30)))
    allowance = int(m.get_config(
        "voice_free_min_member" if is_member else "voice_free_min_guest",
        10 if is_member else 1,
    ))
    with closing(m.db()) as c:
        used = _voice_free_used_today(c, u["user_id"])
        bal = m._total_available(c, u["user_id"])
    free_remaining = max(0, allowance - used)
    paid_minutes = (bal // per_min) if per_min > 0 else max_min
    return {
        "enabled": bool(m.QWEN_API_KEY),
        "perMinCredits": per_min,
        "maxMinutes": max_min,
        "freeMinutesDaily": allowance,
        "freeMinutesRemaining": free_remaining,
        "creditsBalance": bal,
        "estimatedMinutes": free_remaining + paid_minutes,
        "model": m.VOICE_REALTIME_MODEL,
        "isMember": is_member,
    }
