"""Admin dashboard HTML, analytics, plugin moderation, pricing advisor, and user management routes."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from contextlib import closing
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

router = APIRouter()

INTENT_TAGS = ["编程", "写作", "翻译", "学习答疑", "生活咨询", "角色扮演", "办公效率", "信息查询", "其他"]

_bg_tasks: set[Any] = set()
_BG_MAX = 64


from app import admin_guard as _admin_guard_dep

def _core() -> Any:
    import app as _m

    return _m


def _admin_log(c: sqlite3.Connection, action: str, target_user: str, detail: str) -> None:
    c.execute(
        "INSERT INTO admin_log(ts, action, target_user, detail) VALUES(?,?,?,?)",
        (_core().now_ms(), action, target_user, detail),
    )


def _csv_cell(v: Any) -> str:
    s = "" if v is None else str(v)
    if s and s[0] in ("=", "+", "-", "@"):
        s = "'" + s
    if any(ch in s for ch in (",", '"', "\n", "\r")):
        s = '"' + s.replace('"', '""') + '"'
    return s


async def _qwen_complete(
    messages: list[dict[str, str]],
    max_tokens: int = 1400,
    timeout: float = 90,
) -> str | None:
    m = _core()
    prov = m.PROVIDERS.get("qwen", {})
    base, key = (prov.get("base_url") or "").rstrip("/"), prov.get("api_key") or ""
    if not base or not key:
        return None
    import httpx

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                f"{base}/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={
                    "model": m.DEFAULT_MODEL, "messages": messages,
                    "max_tokens": max_tokens, "temperature": 0.4, "stream": False,
                },
            )
        if resp.status_code >= 400:
            return None
        data = resp.json()
        return ((data.get("choices") or [{}])[0].get("message") or {}).get("content")
    except Exception:  # noqa: BLE001 — 分析失败不该让后台 500
        return None


def _fire_bg(coro: Any) -> None:
    if len(_bg_tasks) >= _BG_MAX:
        coro.close()
        return
    try:
        t = asyncio.create_task(coro)
        _bg_tasks.add(t)
        t.add_done_callback(_bg_tasks.discard)
    except RuntimeError:
        coro.close()


async def _tag_intent(user_id: str, text: str) -> None:
    m = _core()
    text = (text or "").strip()
    if not text:
        return
    try:
        out = await m._qwen_complete(
            [
                {"role": "system", "content":
                 "你是意图分类器。把用户消息归到且仅归到以下类别之一,只输出类别名(四个字以内)、不要解释:"
                 + "、".join(INTENT_TAGS)},
                {"role": "user", "content": text[:400]},
            ],
            max_tokens=8,
            timeout=8,
        )
        if not out:
            return
        tag = next((t for t in INTENT_TAGS if t in out), "其他")
        with closing(m.db()) as c:
            c.execute(
                "INSERT INTO message_tags(user_id, tag, model, ts) VALUES(?,?,?,?)",
                (user_id, tag, m.DEFAULT_MODEL, m.now_ms()),
            )
            c.commit()
    except Exception:  # noqa: BLE001 — 后台打标签失败绝不冒泡
        pass


def _collect_analysis() -> dict[str, Any]:
    m = _core()
    now = m.now_ms()
    day = 86_400_000
    with closing(m.db()) as c:
        rows = c.execute(
            "SELECT u.user_id, u.email, u.mobile, u.credits, u.member_expire_at, u.banned, u.created_at, "
            "(SELECT COALESCE(SUM(credits),0) FROM usage_log WHERE user_id=u.user_id) chat_spent, "
            "(SELECT COUNT(*) FROM usage_log WHERE user_id=u.user_id) chat_calls, "
            "(SELECT COUNT(*) FROM media_log WHERE user_id=u.user_id AND kind='image') img, "
            "(SELECT COUNT(*) FROM media_log WHERE user_id=u.user_id AND kind='video') vid, "
            "(SELECT COALESCE(SUM(credits),0) FROM media_log WHERE user_id=u.user_id) media_spent, "
            "(SELECT MAX(ts) FROM usage_log WHERE user_id=u.user_id) last_chat, "
            "(SELECT MAX(ts) FROM media_log WHERE user_id=u.user_id) last_media "
            "FROM users u"
        ).fetchall()
        tag_rows = c.execute("SELECT user_id, tag, COUNT(*) n FROM message_tags GROUP BY user_id, tag").fetchall()
        dist_rows = c.execute("SELECT tag, COUNT(*) n FROM message_tags GROUP BY tag ORDER BY n DESC").fetchall()

    top_tag: dict[str, str] = {}
    _best: dict[str, int] = {}
    for tr in tag_rows:
        if tr["n"] > _best.get(tr["user_id"], 0):
            _best[tr["user_id"]] = tr["n"]
            top_tag[tr["user_id"]] = tr["tag"]
    tag_dist = [{"tag": d["tag"], "n": d["n"]} for d in dist_rows]

    def mask(e: str) -> str:
        if "@" in e:
            loc, dom = e.split("@", 1)
            return loc[:1] + "***@" + dom
        return (e[:3] + "***") if len(e) > 3 else "用户"

    feats, seg_counts = [], {"高价值": 0, "待转化": 0, "活跃普通": 0, "沉睡": 0, "封禁": 0}
    for r in rows:
        member = r["member_expire_at"] > now
        total_spent = (r["chat_spent"] or 0) + (r["media_spent"] or 0)
        media_calls = (r["img"] or 0) + (r["vid"] or 0)
        activity = (r["chat_calls"] or 0) + media_calls
        last = max(r["last_chat"] or 0, r["last_media"] or 0, r["created_at"] or 0)
        days_idle = round((now - last) / day, 1) if last else None
        if r["banned"]:
            seg = "封禁"
        elif activity == 0 or (days_idle is not None and days_idle > 14):
            seg = "沉睡"
        elif member or (r["credits"] or 0) >= 500:
            seg = "高价值"
        elif (not member) and (media_calls >= 5 or total_spent >= 40):
            seg = "待转化"
        else:
            seg = "活跃普通"
        seg_counts[seg] += 1
        email = r["email"] or r["mobile"] or r["user_id"]
        feats.append({
            "email": email, "label": mask(email), "uid": r["user_id"],
            "member": member, "banned": bool(r["banned"]), "balance": r["credits"],
            "totalSpent": total_spent, "chatSpent": r["chat_spent"] or 0, "chatCalls": r["chat_calls"] or 0,
            "img": r["img"] or 0, "vid": r["vid"] or 0, "mediaSpent": r["media_spent"] or 0,
            "daysIdle": days_idle, "seg": seg, "topTag": top_tag.get(r["user_id"]),
        })
    convert = sorted(
        [f for f in feats if f["seg"] == "待转化"],
        key=lambda x: (x["img"] + x["vid"], x["totalSpent"]), reverse=True,
    )[:5]
    vip = sorted([f for f in feats if f["seg"] == "高价值"], key=lambda x: x["totalSpent"], reverse=True)[:5]
    churn = sorted(
        [f for f in feats if not f["banned"] and (f["chatCalls"] + f["img"] + f["vid"]) > 0
         and ((f["daysIdle"] or 0) > 7 or ((not f["member"]) and (f["balance"] or 0) < 20))],
        key=lambda x: (x["daysIdle"] or 0), reverse=True,
    )[:5]
    return {"now": now, "users": len(feats), "segments": seg_counts, "tagDist": tag_dist,
            "convert": convert, "vip": vip, "churn": churn, "feats": feats}


def _profit_snapshot() -> dict[str, Any]:
    m = _core()
    now = m.now_ms()
    with closing(m.db()) as c:
        rev = c.execute("SELECT COALESCE(SUM(amount_fen),0) fen, COUNT(*) n FROM orders WHERE status='PAID'").fetchone()
        g = c.execute(
            "SELECT COALESCE(SUM(tokens_in),0) tin, COALESCE(SUM(tokens_out),0) tout, "
            "COALESCE(SUM(credits),0) cr, COUNT(*) calls FROM usage_log"
        ).fetchone()
        med = c.execute(
            "SELECT SUM(CASE WHEN kind='image' THEN 1 ELSE 0 END) img, "
            "SUM(CASE WHEN kind='video' THEN 1 ELSE 0 END) vid, "
            "COALESCE(SUM(credits),0) cr FROM media_log"
        ).fetchone()
        usr = c.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(credits),0) bal, COALESCE(SUM(free_granted),0) fg, "
            "SUM(CASE WHEN member_expire_at>? THEN 1 ELSE 0 END) mem FROM users", (now,)
        ).fetchone()
        act = c.execute(
            "SELECT COUNT(*) n FROM (SELECT user_id FROM usage_log UNION SELECT user_id FROM media_log)"
        ).fetchone()
        pp = c.execute(
            "SELECT COALESCE(SUM(ABS(delta)),0) cr, COUNT(*) n FROM credit_transactions WHERE source='plugin_pay'"
        ).fetchone()
        registry = c.execute(
            "SELECT SUM(CASE WHEN status='approved' THEN 1 ELSE 0 END) approved, "
            "SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) pending, "
            "COUNT(*) total FROM registry_assets WHERE type='plugin'"
        ).fetchone()
    revenue = (rev["fen"] or 0) / 100.0
    img_n, vid_n = med["img"] or 0, med["vid"] or 0
    chat_cost = g["tin"] / 1e6 * m.QWEN_IN_PRICE + g["tout"] / 1e6 * m.QWEN_OUT_PRICE
    media_cost = img_n * m.AGNES_IMAGE_COST + vid_n * m.AGNES_VIDEO_COST
    cost_full = chat_cost + media_cost
    cost_now = (0.0 if m.QWEN_FREE_QUOTA else chat_cost) + media_cost
    credits_spent = (g["cr"] or 0) + (med["cr"] or 0)
    users_n, active_n = usr["n"] or 0, act["n"] or 0
    outstanding = usr["bal"] or 0
    return {
        "revenue": round(revenue, 2), "paidOrders": rev["n"] or 0,
        "users": users_n, "members": usr["mem"] or 0, "activeUsers": active_n,
        "tokensIn": g["tin"] or 0, "tokensOut": g["tout"] or 0, "chatCalls": g["calls"] or 0,
        "imageCalls": img_n, "videoCalls": vid_n,
        "creditsSpent": credits_spent, "servedValue": round(credits_spent * m.CREDIT_PRICE, 2),
        "freeGranted": usr["fg"] or 0,
        "outstandingCredits": outstanding, "outstandingLiability": round(outstanding * m.CREDIT_PRICE, 2),
        "costFull": round(cost_full, 4), "chatCostFull": round(chat_cost, 4), "mediaCostFull": round(media_cost, 4),
        "costNow": round(cost_now, 4),
        "grossFull": round(revenue - cost_full, 2),
        "grossMarginFull": round((revenue - cost_full) / revenue * 100, 1) if revenue > 0 else None,
        "subsidyFull": round(cost_full - revenue, 4),
        "costPerActiveFull": round(cost_full / active_n, 4) if active_n else 0,
        "arpu": round(revenue / users_n, 2) if users_n else 0,
        "costPerCreditFull": round(cost_full / credits_spent, 5) if credits_spent else 0,
        "creditPrice": m.CREDIT_PRICE, "freeQuota": m.QWEN_FREE_QUOTA,
        "prices": {
            "qwenIn": m.QWEN_IN_PRICE, "qwenOut": m.QWEN_OUT_PRICE,
            "agnesImage": m.AGNES_IMAGE_COST, "agnesVideo": m.AGNES_VIDEO_COST,
        },
        "pluginPayCredits": pp["cr"] or 0,
        "pluginPayOrders": pp["n"] or 0,
        "pluginPayRevenue": round((pp["cr"] or 0) * m.CREDIT_PRICE, 2),
        "registry": {
            "totalPlugins": registry["total"] or 0,
            "approvedPlugins": registry["approved"] or 0,
            "pendingReview": registry["pending"] or 0,
        },
    }


def _extract_json_array(text: str | None) -> list[Any]:
    if not text:
        return []
    match = re.search(r"\[.*\]", text, re.S)
    if not match:
        return []
    try:
        v = json.loads(match.group(0))
        return v if isinstance(v, list) else []
    except (ValueError, TypeError):
        return []


@router.get("/admin/api/plugins")
def admin_plugin_list(
    status: str = "pending", type: str = "",
    _: bool = Depends(_admin_guard_dep),
) -> dict[str, Any]:
    with closing(_core().db()) as c:
        sql = (
            "SELECT id, slug, type, kind, version, name, description, category, "
            "status, reject_reason, moderation_status, moderation_reason, "
            "author_id, body_size, checksum, created_at, updated_at "
            "FROM registry_assets WHERE 1"
        )
        params: list[Any] = []
        if status:
            sql += " AND status=?"
            params.append(status)
        if type:
            sql += " AND type=?"
            params.append(type)
        rows = c.execute(sql + " ORDER BY created_at DESC LIMIT 200", params).fetchall()
    return {"success": True, "data": [dict(r) for r in rows]}


@router.post("/admin/api/plugins/{slug}/approve")
def admin_plugin_approve(slug: str, request: Request, _: bool = Depends(_admin_guard_dep)) -> dict[str, Any]:
    m = _core()
    aid = f"plugin/{slug}"
    with closing(m.db()) as c:
        r = c.execute("SELECT id FROM registry_assets WHERE id=?", (aid,)).fetchone()
        if not r:
            raise HTTPException(404, "插件不存在")
        c.execute(
            "UPDATE registry_assets SET status='approved', reject_reason='', updated_at=? WHERE id=?",
            (m.now_ms(), aid),
        )
        _admin_log(c, "plugin_approve", aid, f"slug={slug} ip={m.client_ip(request)}")
        c.commit()
    return {"success": True}


@router.post("/admin/api/plugins/{slug}/reject")
def admin_plugin_reject(
    slug: str, body: dict[str, Any], request: Request, _: bool = Depends(_admin_guard_dep),
) -> dict[str, Any]:
    m = _core()
    aid = f"plugin/{slug}"
    reason = str(body.get("reason") or "")[:500]
    with closing(m.db()) as c:
        r = c.execute("SELECT id FROM registry_assets WHERE id=?", (aid,)).fetchone()
        if not r:
            raise HTTPException(404, "插件不存在")
        c.execute(
            "UPDATE registry_assets SET status='rejected', reject_reason=?, updated_at=? WHERE id=?",
            (reason, m.now_ms(), aid),
        )
        _admin_log(c, "plugin_reject", aid, f"slug={slug} reason={reason} ip={m.client_ip(request)}")
        c.commit()
    return {"success": True}


@router.get("/admin/api/profit/timeseries")
def admin_profit_timeseries(days: int = 30, _: bool = Depends(_admin_guard_dep)) -> dict[str, Any]:
    m = _core()
    days = max(1, min(days, 365))
    cutoff = m.now_ms() - days * 86_400_000
    with closing(m.db()) as c:
        rev_rows = c.execute(
            "SELECT date(created_at/1000,'unixepoch') d, SUM(amount_fen)/100.0 rev, COUNT(*) n "
            "FROM orders WHERE status='PAID' AND created_at>=? GROUP BY d", (cutoff,),
        ).fetchall()
        usr_rows = c.execute(
            "SELECT date(created_at/1000,'unixepoch') d, COUNT(*) n "
            "FROM users WHERE created_at>=? GROUP BY d", (cutoff,),
        ).fetchall()
        chat_rows = c.execute(
            "SELECT date(ts/1000,'unixepoch') d, COUNT(*) calls, "
            "COALESCE(SUM(tokens_in+tokens_out),0) tokens, COALESCE(SUM(credits),0) cr "
            "FROM usage_log WHERE ts>=? GROUP BY d", (cutoff,),
        ).fetchall()
        plugin_rows = c.execute(
            "SELECT date(ts/1000,'unixepoch') d, COALESCE(SUM(ABS(delta)),0) cr, COUNT(*) n "
            "FROM credit_transactions WHERE source='plugin_pay' AND ts>=? GROUP BY d", (cutoff,),
        ).fetchall()
        creator_rows = c.execute(
            "SELECT date(ts/1000,'unixepoch') d, COALESCE(SUM(delta),0) cr, COUNT(*) n "
            "FROM credit_transactions WHERE source='creator_revenue' AND ts>=? GROUP BY d", (cutoff,),
        ).fetchall()

    days_map: dict[str, dict[str, Any]] = {}
    for r in rev_rows:
        days_map.setdefault(r["d"], {})["revenue"] = round(r["rev"] or 0, 2)
        days_map[r["d"]]["paidOrders"] = r["n"]
    for r in usr_rows:
        days_map.setdefault(r["d"], {})["newUsers"] = r["n"]
    for r in chat_rows:
        days_map.setdefault(r["d"], {})["chatCalls"] = r["calls"]
        days_map[r["d"]]["tokens"] = r["tokens"]
        days_map[r["d"]]["creditsSpent"] = r["cr"]
    for r in plugin_rows:
        days_map.setdefault(r["d"], {})["pluginPayCredits"] = r["cr"]
        days_map[r["d"]]["pluginPayOrders"] = r["n"]
    for r in creator_rows:
        days_map.setdefault(r["d"], {})["creatorPayoutCredits"] = r["cr"]
        days_map[r["d"]]["creatorPayoutCount"] = r["n"]

    data = sorted([{"date": d, **v} for d, v in days_map.items()])
    return {"success": True, "days": days, "data": data}


@router.get("/admin", response_class=HTMLResponse)
@router.get("/admin/", response_class=HTMLResponse)
def admin_page() -> HTMLResponse:
    m = _core()
    if not m.ADMIN_TOKEN:
        raise HTTPException(status_code=404, detail="not found")
    return HTMLResponse(m.ADMIN_HTML, headers={
        "X-Robots-Tag": "noindex",
        "Content-Security-Policy": (
            "default-src 'self'; img-src 'self' data:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; base-uri 'none'; form-action 'none'"
        ),
    })


@router.get("/admin/api/config")
def admin_config_list(_: bool = Depends(_admin_guard_dep)) -> dict[str, Any]:
    m = _core()
    items = [
        {"key": k, "value": m.get_config(k, dflt), "default": dflt, "label": label}
        for k, (dflt, label) in m.PRICING_KEYS.items()
    ]
    return {"items": items}


@router.post("/admin/api/config")
def admin_config_set(body: dict[str, Any], _: bool = Depends(_admin_guard_dep)) -> dict[str, Any]:
    m = _core()
    key = str(body.get("key") or "").strip()
    if key not in m.PRICING_KEYS:
        raise HTTPException(400, f"不可调整的配置项: {key}")
    default = m.PRICING_KEYS[key][0]
    raw = body.get("value")
    try:
        if isinstance(default, bool):
            val: Any = str(raw).strip().lower() in ("1", "true", "yes", "on")
        elif isinstance(default, int):
            val = int(float(raw))
        elif isinstance(default, float):
            val = float(raw)
        else:
            val = str(raw)
    except (ValueError, TypeError):
        raise HTTPException(400, "值类型不对")
    if isinstance(val, (int, float)) and not isinstance(val, bool) and val < 0:
        raise HTTPException(400, "不能为负")
    m.set_config(key, val)
    return {"ok": True, "key": key, "value": m.get_config(key, default)}


@router.get("/admin/api/stats")
def admin_stats(_: bool = Depends(_admin_guard_dep)) -> dict[str, Any]:
    m = _core()
    with closing(m.db()) as c:
        u = c.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(credits),0) cr, COALESCE(SUM(free_granted),0) fg, "
            "SUM(CASE WHEN member_expire_at > ? THEN 1 ELSE 0 END) mem, "
            "SUM(CASE WHEN banned THEN 1 ELSE 0 END) ban, "
            "SUM(CASE WHEN invited_by IS NOT NULL THEN 1 ELSE 0 END) inv FROM users",
            (m.now_ms(),),
        ).fetchone()
        o = c.execute(
            "SELECT COUNT(*) n, SUM(CASE WHEN status='PAID' THEN 1 ELSE 0 END) paid, "
            "COALESCE(SUM(CASE WHEN status='PAID' THEN amount_fen ELSE 0 END),0) rev FROM orders"
        ).fetchone()
        g = c.execute(
            "SELECT COALESCE(SUM(tokens_in),0) tin, COALESCE(SUM(tokens_out),0) tout, "
            "COALESCE(SUM(credits),0) spent, COUNT(*) calls FROM usage_log"
        ).fetchone()
        med = c.execute(
            "SELECT SUM(CASE WHEN kind='image' THEN 1 ELSE 0 END) img, "
            "SUM(CASE WHEN kind='video' THEN 1 ELSE 0 END) vid, "
            "COALESCE(SUM(credits),0) mspent FROM media_log"
        ).fetchone()
    return {
        "users": u["n"], "totalCredits": u["cr"], "freeGranted": u["fg"],
        "members": u["mem"] or 0, "banned": u["ban"] or 0, "invited": u["inv"] or 0,
        "orders": o["n"], "paidOrders": o["paid"] or 0, "revenueFen": o["rev"],
        "tokensIn": g["tin"], "tokensOut": g["tout"], "creditsSpent": g["spent"], "calls": g["calls"],
        "imageCalls": med["img"] or 0, "videoCalls": med["vid"] or 0, "mediaSpent": med["mspent"],
    }


@router.get("/admin/api/users")
def admin_users(_: bool = Depends(_admin_guard_dep), q: str = "", limit: int = 50, offset: int = 0) -> dict[str, Any]:
    m = _core()
    limit = max(1, min(200, limit))
    offset = max(0, offset)
    where, params = "", []
    if q.strip():
        like = f"%{q.strip()}%"
        where = "WHERE user_id LIKE ? OR email LIKE ? OR mobile LIKE ? OR invite_code LIKE ?"
        params = [like, like, like, like]
    with closing(m.db()) as c:
        total = c.execute(f"SELECT COUNT(*) n FROM users {where}", params).fetchone()["n"]
        rows = c.execute(
            f"SELECT user_id, email, mobile, nickname, credits, free_granted, member_expire_at, "
            f"banned, invite_code, invited_by, created_at, "
            f"(SELECT COALESCE(SUM(credits),0) FROM usage_log WHERE usage_log.user_id = users.user_id) AS spent, "
            f"(SELECT COUNT(*) FROM usage_log WHERE usage_log.user_id = users.user_id) AS calls, "
            f"(SELECT COUNT(*) FROM media_log WHERE media_log.user_id = users.user_id AND kind='image') AS image_calls, "
            f"(SELECT COUNT(*) FROM media_log WHERE media_log.user_id = users.user_id AND kind='video') AS video_calls, "
            f"(SELECT COALESCE(SUM(credits),0) FROM media_log WHERE media_log.user_id = users.user_id) AS media_spent "
            f"FROM users {where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
            params + [limit, offset],
        ).fetchall()
    now = m.now_ms()
    return {"total": total, "items": [
        {"userId": r["user_id"], "email": r["email"], "mobile": r["mobile"], "nickname": r["nickname"],
         "credits": r["credits"], "freeGranted": r["free_granted"],
         "spent": r["spent"], "calls": r["calls"],
         "imageCalls": r["image_calls"], "videoCalls": r["video_calls"], "mediaSpent": r["media_spent"],
         "memberActive": r["member_expire_at"] > now, "memberExpireAt": r["member_expire_at"],
         "banned": bool(r["banned"]), "inviteCode": r["invite_code"], "invitedBy": r["invited_by"],
         "createdAt": r["created_at"]} for r in rows
    ]}


@router.post("/admin/api/users/{uid}/credits")
def admin_adjust_credits(uid: str, body: dict[str, Any], _: bool = Depends(_admin_guard_dep)) -> dict[str, Any]:
    m = _core()
    try:
        delta = int(body.get("delta"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="delta 必须是整数")
    if delta == 0 or abs(delta) > 10_000_000:
        raise HTTPException(status_code=400, detail="delta 超出范围")
    reason = str(body.get("reason", ""))[:200]
    with closing(m.db()) as c:
        cur = m._user(c, uid)
        if cur is None:
            raise HTTPException(status_code=404, detail="用户不存在")
        before = cur["credits"]
        c.execute("UPDATE users SET credits = MAX(0, credits + ?) WHERE user_id = ?", (delta, uid))
        bal = m._user(c, uid)["credits"]
        applied = bal - before
        _admin_log(c, "credits", uid, f"req_delta={delta} applied={applied} reason={reason} {before}->{bal}")
        if applied:
            m._record_credit_txn(
                c, uid, applied, source="admin_adjust",
                detail=f"管理后台调整: {reason}", ref_id="admin",
            )
        c.commit()
    return {"ok": True, "balance": bal}


@router.post("/admin/api/users/{uid}/membership")
def admin_membership(uid: str, body: dict[str, Any], _: bool = Depends(_admin_guard_dep)) -> dict[str, Any]:
    m = _core()
    try:
        days = int(body.get("days"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="days 必须是整数")
    if abs(days) > 3650:
        raise HTTPException(status_code=400, detail="days 超出范围")
    reason = str(body.get("reason", ""))[:200]
    with closing(m.db()) as c:
        if m._user(c, uid) is None:
            raise HTTPException(status_code=404, detail="用户不存在")
        c.execute(
            "UPDATE users SET member_expire_at = MAX(0, MAX(member_expire_at, ?) + ?) WHERE user_id = ?",
            (m.now_ms(), days * 24 * 3600 * 1000, uid),
        )
        new_exp = m._user(c, uid)["member_expire_at"]
        _admin_log(c, "membership", uid, f"days={days} reason={reason} -> exp={new_exp}")
        c.commit()
    return {"ok": True, "memberExpireAt": new_exp, "memberActive": new_exp > m.now_ms()}


@router.post("/admin/api/users/{uid}/ban")
async def admin_ban(uid: str, body: dict[str, Any], _: bool = Depends(_admin_guard_dep)) -> dict[str, Any]:
    m = _core()
    if not isinstance(body.get("banned"), bool):
        raise HTTPException(status_code=400, detail="banned 必须是 true 或 false")
    banned = 1 if body["banned"] else 0
    reason = str(body.get("reason", ""))[:200]
    with closing(m.db()) as c:
        if m._user(c, uid) is None:
            raise HTTPException(status_code=404, detail="用户不存在")
        c.execute("UPDATE users SET banned = ?, token_version = token_version + 1 WHERE user_id = ?", (banned, uid))
        _admin_log(c, "ban", uid, f"banned={banned} reason={reason}")
        c.commit()
    if banned:
        await m._remote_close_user(uid)
    return {"ok": True, "banned": bool(banned)}


@router.get("/admin/api/usage")
def admin_usage(_: bool = Depends(_admin_guard_dep), uid: str = "", limit: int = 100) -> dict[str, Any]:
    limit = max(1, min(500, limit))
    where, params = "", []
    if uid.strip():
        where = "WHERE g.user_id = ?"
        params = [uid.strip()]
    with closing(_core().db()) as c:
        rows = c.execute(
            f"SELECT g.id, g.user_id, g.model, g.tokens_in, g.tokens_out, g.credits, g.ts, "
            f"u.email, u.mobile FROM usage_log g LEFT JOIN users u ON u.user_id = g.user_id "
            f"{where} ORDER BY g.id DESC LIMIT ?",
            params + [limit],
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.get("/admin/api/usage.csv")
def admin_usage_csv(request: Request, _: bool = Depends(_admin_guard_dep)) -> PlainTextResponse:
    m = _core()
    cols = ["id", "user_id", "email", "mobile", "model", "tokens_in", "tokens_out", "credits", "ts"]
    with closing(m.db()) as c:
        rows = c.execute(
            "SELECT g.id, g.user_id, u.email, u.mobile, g.model, g.tokens_in, g.tokens_out, "
            "g.credits, g.ts FROM usage_log g LEFT JOIN users u ON u.user_id = g.user_id ORDER BY g.id DESC"
        ).fetchall()
        _admin_log(c, "export_usage_csv", "*", f"rows={len(rows)} ip={m.client_ip(request)}")
        c.commit()
    lines = [",".join(cols)] + [",".join(_csv_cell(r[k]) for k in cols) for r in rows]
    return PlainTextResponse(
        "\n".join(lines),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=usage.csv"},
    )


@router.get("/admin/api/orders")
def admin_orders(_: bool = Depends(_admin_guard_dep), limit: int = 100) -> dict[str, Any]:
    limit = max(1, min(500, limit))
    with closing(_core().db()) as c:
        rows = c.execute(
            "SELECT o.order_no, o.user_id, u.email, u.mobile, o.goods_id, o.amount_fen, o.status, "
            "o.created_at FROM orders o LEFT JOIN users u ON u.user_id = o.user_id ORDER BY o.created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.get("/admin/api/logs")
def admin_logs(_: bool = Depends(_admin_guard_dep), limit: int = 100) -> dict[str, Any]:
    limit = max(1, min(500, limit))
    with closing(_core().db()) as c:
        rows = c.execute("SELECT id, ts, action, target_user, detail FROM admin_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.get("/admin/api/crashes")
def admin_crashes(_: bool = Depends(_admin_guard_dep), limit: int = 100) -> dict[str, Any]:
    limit = max(1, min(500, limit))
    with closing(_core().db()) as c:
        rows = c.execute(
            "SELECT id, device_model, manufacturer, os_version, sdk_int, app_version, "
            "app_version_code, stack_trace, thread_name, available_mem_mb, total_mem_mb, "
            "occurred_at, client_ip, created_at FROM crash_reports ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.post("/admin/api/ai-analysis")
async def admin_ai_analysis(request: Request, _: bool = Depends(_admin_guard_dep)) -> dict[str, Any]:
    m = _core()
    m.rate_limit(f"aianalysis:{m.client_ip(request)}", 6, 60)
    d = _collect_analysis()
    brief = {
        "总用户": d["users"], "分群计数": d["segments"], "全站用途分布": d["tagDist"],
        "用户行为(节选)": [
            {"用户": f["label"], "分群": f["seg"], "会员": f["member"], "余额": f["balance"],
             "累计消耗": f["totalSpent"], "聊天次数": f["chatCalls"], "生图": f["img"],
             "生视频": f["vid"], "闲置天数": f["daysIdle"], "主要用途": f["topTag"]}
            for f in d["feats"][:40]
        ],
    }
    sys_p = (
        "你是 Octopus(手机 AI 自动化助手 App)的数据运营分析师。下面是后台用户的"
        "【行为元数据 + 意图粗标签】。重要:平台不存任何聊天原文/图片 prompt,"
        "「用途/主要用途」只是粗分类标签,可据此描述用户用来做什么,但不要编造标签之外的细节。"
        "请用中文输出一份简洁务实的经营分析:①整体快照(含『用户主要用来做啥』的用途分布解读);"
        "②各分群画像与典型代表(用脱敏代号);③转化/流失重点名单及理由;④3 条可执行运营动作。"
        "markdown 小标题+要点,不说空话。"
    )
    report = await m._qwen_complete(
        [{"role": "system", "content": sys_p},
         {"role": "user", "content": "数据(JSON):\n" + json.dumps(brief, ensure_ascii=False)}],
        max_tokens=1400,
    )
    strip = lambda arr: [
        {k: f[k] for k in ("email", "seg", "member", "balance", "totalSpent", "img", "vid", "daysIdle")}
        for f in arr
    ]
    return {
        "generatedAt": d["now"], "users": d["users"], "segments": d["segments"], "tagDist": d["tagDist"],
        "convert": strip(d["convert"]), "vip": strip(d["vip"]), "churn": strip(d["churn"]),
        "llm": {
            "available": report is not None, "report": report,
            "note": None if report else "未配置 qwen(本地 mock 无 key)。结构化分群为规则实时计算;接入 qwen 的盒子上会自动生成 AI 叙述。",
        },
    }


@router.get("/admin/api/cost-trend")
def admin_cost_trend(_: bool = Depends(_admin_guard_dep), limit: int = 90) -> dict[str, Any]:
    limit = max(1, min(limit, 500))
    with closing(_core().db()) as c:
        rows = c.execute(
            "SELECT ts, revenue, cost_full, cost_now, credits_spent, gross_margin_full, "
            "cost_per_credit_full, active_users, members, subsidy_full "
            "FROM cost_snapshots ORDER BY ts DESC LIMIT ?", (limit,),
        ).fetchall()
    return {"snapshots": [dict(r) for r in rows], "count": len(rows)}


@router.post("/admin/api/cost-trend/snapshot")
def admin_cost_snapshot_now(_: bool = Depends(_admin_guard_dep)) -> dict[str, Any]:
    snap = _core()._take_cost_snapshot()
    return {"ok": True, "snapshot": {
        "revenue": snap.get("revenue", 0), "costFull": snap.get("costFull", 0),
        "grossMarginFull": snap.get("grossMarginFull"), "costPerCreditFull": snap.get("costPerCreditFull", 0),
    }}


@router.post("/admin/api/pricing/advise")
async def admin_pricing_advise(_: bool = Depends(_admin_guard_dep)) -> dict[str, Any]:
    m = _core()
    snap = m._profit_snapshot()
    knobs = [
        {"key": k, "current": m.get_config(k, dflt), "default": dflt, "说明": label}
        for k, (dflt, label) in m.PRICING_KEYS.items()
    ]
    ctx = {
        "成本": {
            "每积分真实成本": snap.get("costPerCreditFull"),
            "满负荷毛利率%": snap.get("grossMarginFull"),
            "满负荷净补贴": snap.get("subsidyFull"),
            "活跃用户": snap.get("activeUsers"),
            "会员数": snap.get("members"),
            "积分售价": snap.get("creditPrice"),
        },
        "可调参数": knobs,
    }
    sys_p = (
        "你是 Octopus 平台的定价策略师。给你【当前成本/毛利快照】和【可调定价参数(含当前值/默认值/说明)】。"
        "基于成本与毛利给出**具体、克制**的调价建议——只针对『可调参数』里的 key,给建议新值+一句话理由。"
        "规则:①只输出 JSON 数组,别的字一个都不要;②每项形如 "
        '{"key":"voice_credits_per_min","suggested":6,"reason":"毛利偏薄,小幅上调"};'
        "③新值必须数字、非负、与当前值同量级(别乱翻倍);④没有要调的返回 []。"
    )
    out = await m._qwen_complete(
        [{"role": "system", "content": sys_p},
         {"role": "user", "content": json.dumps(ctx, ensure_ascii=False)}],
        max_tokens=600,
    )
    stored = []
    now = m.now_ms()
    with closing(m.db()) as c:
        for item in _extract_json_array(out):
            if not isinstance(item, dict):
                continue
            key = str(item.get("key") or "").strip()
            if key not in m.PRICING_KEYS:
                continue
            default = m.PRICING_KEYS[key][0]
            if isinstance(default, bool):
                continue
            try:
                sug = float(item.get("suggested"))
            except (TypeError, ValueError):
                continue
            if sug < 0:
                continue
            sug = min(sug, float(max((default * 10) if default else 100, 100)))
            sug_val: Any = int(sug) if isinstance(default, int) else round(sug, 4)
            cur = m.get_config(key, default)
            if sug_val == cur:
                continue
            ins = c.execute(
                "INSERT INTO pricing_proposals(config_key, current_value, suggested_value, reason, status, created_at) "
                "VALUES(?,?,?,?,'pending',?)",
                (key, str(cur), str(sug_val), str(item.get("reason") or "")[:200], now),
            )
            stored.append({
                "id": ins.lastrowid, "key": key, "current": cur,
                "suggested": sug_val, "reason": str(item.get("reason") or "")[:200],
            })
        c.commit()
    return {
        "ok": True, "proposals": stored, "llmAvailable": out is not None,
        "note": None if out is not None else "未配置 qwen(本地无 key);盒子上会真出建议。",
    }


@router.get("/admin/api/pricing/proposals")
def admin_pricing_proposals(_: bool = Depends(_admin_guard_dep), status: str = "pending", limit: int = 50) -> dict[str, Any]:
    limit = max(1, min(limit, 200))
    with closing(_core().db()) as c:
        if status:
            rows = c.execute(
                "SELECT * FROM pricing_proposals WHERE status=? ORDER BY id DESC LIMIT ?", (status, limit),
            ).fetchall()
        else:
            rows = c.execute("SELECT * FROM pricing_proposals ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return {"proposals": [dict(r) for r in rows]}


@router.post("/admin/api/pricing/proposals/{pid}/approve")
def admin_pricing_approve(pid: int, _: bool = Depends(_admin_guard_dep)) -> dict[str, Any]:
    m = _core()
    with closing(m.db()) as c:
        p = c.execute("SELECT * FROM pricing_proposals WHERE id=?", (pid,)).fetchone()
        if not p:
            raise HTTPException(404, "建议不存在")
        if p["status"] != "pending":
            raise HTTPException(400, "该建议已处理")
        key = p["config_key"]
        if key not in m.PRICING_KEYS:
            raise HTTPException(400, "配置项已失效")
        default = m.PRICING_KEYS[key][0]
        try:
            val: Any = int(float(p["suggested_value"])) if isinstance(default, int) else float(p["suggested_value"])
        except (ValueError, TypeError):
            raise HTTPException(400, "建议值非法")
        if isinstance(val, (int, float)) and val < 0:
            raise HTTPException(400, "不能为负")
        c.execute("UPDATE pricing_proposals SET status='approved', decided_at=? WHERE id=?", (m.now_ms(), pid))
        c.commit()
    m.set_config(key, val)
    return {"ok": True, "key": key, "value": m.get_config(key, default)}


@router.post("/admin/api/pricing/proposals/{pid}/reject")
def admin_pricing_reject(pid: int, _: bool = Depends(_admin_guard_dep)) -> dict[str, Any]:
    m = _core()
    with closing(m.db()) as c:
        cur = c.execute(
            "UPDATE pricing_proposals SET status='rejected', decided_at=? WHERE id=? AND status='pending'",
            (m.now_ms(), pid),
        )
        c.commit()
    if cur.rowcount == 0:
        raise HTTPException(400, "建议不存在或已处理")
    return {"ok": True}


@router.get("/admin/api/profit")
def admin_profit(_: bool = Depends(_admin_guard_dep)) -> dict[str, Any]:
    return _core()._profit_snapshot()


@router.post("/admin/api/profit-advisor")
async def admin_profit_advisor(request: Request, _: bool = Depends(_admin_guard_dep)) -> dict[str, Any]:
    m = _core()
    m.rate_limit(f"profitai:{m.client_ip(request)}", 6, 60)
    s = m._profit_snapshot()
    sys_p = (
        "你是 Octopus(手机 AI 自动化助手 App)的增长/财务顾问(CFO 视角)。下面是平台财务与单位经济快照。"
        "背景:平台是 AI 中转(聊天走 qwen 按 token 计成本、生图/生视频走 Agnes 现对平台免费),"
        "用户用积分消费、积分来自赠送或充值;`当前`成本口径是 qwen 仍吃免费额度(≈0),`满负荷`是免费额度用完后的真实上游价。"
        "若收入为 0 说明真实支付(Stripe)尚未上线、消耗全是补贴。请用中文输出务实的经营诊断:"
        "①现状判断(在烧钱补贴还是已盈利、补贴规模);②钱漏在哪(成本结构、最烧钱的环节);"
        "③定价建议(积分倍率/积分售价/会员定价,给具体方向与数值区间);"
        "④盈亏平衡路径(需要多少付费转化/客单价才能打平满负荷成本);⑤风险预警(免费额度耗尽、Agnes 免费不可持续等)。"
        "markdown 小标题+要点,给数不空话。"
    )
    report = await m._qwen_complete(
        [{"role": "system", "content": sys_p},
         {"role": "user", "content": "财务快照(JSON):\n" + json.dumps(s, ensure_ascii=False)}],
        max_tokens=1500,
    )
    return {
        "snapshot": s,
        "llm": {
            "available": report is not None, "report": report,
            "note": None if report else "未配置 qwen(本地 mock 无 key)。财务快照与盈亏平衡为确定性计算、实时可用;接入 qwen 的盒子上会自动生成经营诊断。",
        },
    }
