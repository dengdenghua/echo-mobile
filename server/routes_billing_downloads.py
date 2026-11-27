"""Billing, orders, Stripe webhooks, subscriptions, Shizuku & app OTA download routes."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

router = APIRouter()


from app import actor as _actor_dep

def _core() -> Any:
    import app as _m

    return _m


def _normalize_currency(value: Any) -> str:
    currency = str(value or "CNY").strip().upper()
    if currency not in {"CNY", "USD"}:
        raise HTTPException(status_code=400, detail="不支持的币种")
    return currency


def _goods_credits(goods: dict[str, Any], currency: str) -> tuple[int, int]:
    if currency == "USD":
        paid = int(goods.get("usdCredits", goods["credits"]))
        bonus = int(goods.get("usdBonusCredits", goods.get("bonusCredits", 0)))
        return paid, bonus
    return int(goods["credits"]), int(goods.get("bonusCredits", 0))


def _present_goods(goods: dict[str, Any]) -> dict[str, Any]:
    return {
        **goods,
        "usdCredits": int(goods.get("usdCredits", goods["credits"])),
        "usdBonusCredits": int(goods.get("usdBonusCredits", goods.get("bonusCredits", 0))),
    }


def _goods_amount_minor(goods: dict[str, Any], currency: str) -> int:
    if currency == "USD":
        cents = int(goods.get("priceUsdCents", 0) or 0)
        if cents <= 0:
            raise HTTPException(status_code=400, detail="该套餐暂不支持美元计价")
        return cents
    return int(goods["priceFen"])


def _payment_configured() -> bool:
    provider = _core().PAYMENT_PROVIDER
    if provider == "mock":
        return True
    if provider == "stripe":
        return bool(os.environ.get("STRIPE_SECRET_KEY") and os.environ.get("STRIPE_WEBHOOK_SECRET"))
    prefix = "WECHAT" if provider == "wechat" else "ALIPAY"
    return bool(os.environ.get(f"{prefix}_APP_ID") and os.environ.get(f"{prefix}_PRIVATE_KEY"))


def _create_cashier(order_no: str, goods: dict[str, Any], currency: str, amount_minor: int) -> str:
    provider = _core().PAYMENT_PROVIDER
    if provider == "stripe":
        return _stripe_checkout_url(order_no, goods, currency, amount_minor)
    raise HTTPException(status_code=500, detail=f"payment '{provider}' not wired yet")


def _stripe_checkout_url(order_no: str, goods: dict[str, Any], currency: str, amount_minor: int) -> str:
    import httpx

    secret = os.environ.get("STRIPE_SECRET_KEY", "")
    if not secret:
        raise HTTPException(status_code=503, detail="stripe not configured")
    success_url = os.environ.get("STRIPE_SUCCESS_URL", "https://api.octoapk.com/pay/success")
    cancel_url = os.environ.get("STRIPE_CANCEL_URL", "https://api.octoapk.com/pay/cancel")
    form = {
        "mode": "payment",
        "success_url": success_url,
        "cancel_url": cancel_url,
        "client_reference_id": order_no,
        "metadata[order_no]": order_no,
        "line_items[0][quantity]": "1",
        "line_items[0][price_data][currency]": currency.lower(),
        "line_items[0][price_data][unit_amount]": str(int(amount_minor)),
        "line_items[0][price_data][product_data][name]": str(goods.get("title") or goods["id"]),
    }
    try:
        with httpx.Client(timeout=20) as client:
            resp = client.post(
                "https://api.stripe.com/v1/checkout/sessions",
                data=form,
                headers={"Authorization": f"Bearer {secret}"},
            )
    except httpx.HTTPError as e:
        raise HTTPException(status_code=502, detail="stripe unreachable") from e
    if resp.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"stripe error: {resp.text[:300]}")
    url = resp.json().get("url")
    if not url:
        raise HTTPException(status_code=502, detail="stripe: no checkout url")
    return url


def _settle(c: sqlite3.Connection, order: sqlite3.Row) -> int:
    m = _core()
    if c.execute("UPDATE orders SET status='PAID' WHERE order_no=? AND status='PENDING'",
                 (order["order_no"],)).rowcount != 1:
        return 0
    g = m.GOODS_BY_ID[order["goods_id"]]
    uid = order["user_id"]
    currency = _normalize_currency(order["currency"] or "CNY")
    paid, gift = _goods_credits(g, currency)
    c.execute("UPDATE users SET credits = credits + ? WHERE user_id = ?", (paid, uid))
    m._record_credit_txn(
        c, uid, paid, source="order",
        detail=f"订单 {order['order_no']} {g['title']}",
        ref_id=order["order_no"],
    )
    granted = paid
    if gift > 0:
        cur_month = m._this_month()
        c.execute(
            "UPDATE users SET gift_credits = CASE WHEN gift_month = ? THEN gift_credits + ? ELSE ? END, "
            "gift_month = ? WHERE user_id = ?",
            (cur_month, gift, gift, cur_month, uid),
        )
    member_days = m.MEMBERSHIP_DAYS if g["kind"] == "membership" else int(g.get("memberDays", 0))
    if member_days > 0:
        cur = m._user(c, uid)
        ts = m.now_ms()
        base = max(cur["member_expire_at"], ts)
        cap = ts + m.MEMBER_MAX_DAYS * 24 * 3600 * 1000
        new_exp = min(base + member_days * 24 * 3600 * 1000, cap)
        c.execute("UPDATE users SET member_expire_at = ? WHERE user_id = ?", (new_exp, uid))
    if g["kind"] == "subscription":
        c.execute("UPDATE users SET sub_goods_id = ? WHERE user_id = ?", (g["id"], uid))
    return granted + gift


@router.get("/billing/goods")
def goods(u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    return {"items": [_present_goods(g) for g in _core().GOODS]}


@router.post("/billing/estimate")
def billing_estimate(body: dict[str, Any], u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    model, spec = m._resolve_model(body.get("model"))
    mult = float(spec.get("multiplier", 1.0))
    req_max = body.get("maxTokens")
    max_out = min(req_max, m.MAX_OUTPUT_TOKENS) if isinstance(req_max, int) and req_max > 0 else m.MAX_OUTPUT_TOKENS
    from routes_llm_proxy import _estimate_prompt_tokens
    prompt_est = _estimate_prompt_tokens(body)
    worst_credits = max(1, math.ceil((prompt_est + max_out) / 1000 * m.CREDITS_PER_1K_TOKENS * mult))
    with closing(m.db()) as c:
        free_avail = m._daily_free_available(c, u["user_id"])
    chargeable_credits = max(0, worst_credits - free_avail)
    rmb_per_credit = 69.90 / 1200
    return {
        "model": model,
        "tier": spec.get("tier", ""),
        "multiplier": mult,
        "promptTokensEstimated": prompt_est,
        "maxTokens": max_out,
        "worstCaseCredits": worst_credits,
        "dailyFreeCredits": free_avail,
        "chargeableCredits": chargeable_credits,
        "estimatedRmb": round(chargeable_credits * rmb_per_credit, 4),
    }


@router.post("/billing/orders")
def create_order(body: dict[str, Any], request: Request, u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    m.rate_limit(f"order:{u['user_id']}", m.ORDER_RATE_PER_MINUTE, 60)
    m.rate_limit(f"order_ip:{m.client_ip(request)}", m.ORDER_RATE_PER_MINUTE * 3, 60)
    g = m.GOODS_BY_ID.get(str(body.get("goodsId", "")))
    if g is None:
        raise HTTPException(status_code=400, detail="套餐不存在")
    currency = _normalize_currency(body.get("currency"))
    amount_minor = _goods_amount_minor(g, currency)
    paid_credits, bonus_credits = _goods_credits(g, currency)
    if m.PAYMENT_PROVIDER != "mock" and not _payment_configured():
        raise HTTPException(status_code=503, detail=f"payment '{m.PAYMENT_PROVIDER}' not configured")
    order_no = "O" + secrets.token_hex(10)
    ts = m.now_ms()
    with closing(m.db()) as c:
        c.execute("BEGIN IMMEDIATE")
        cutoff = ts - m.PENDING_ORDER_WINDOW_MS
        pending = c.execute(
            "SELECT COUNT(*) n FROM orders WHERE user_id = ? AND status = 'PENDING' AND created_at >= ?",
            (u["user_id"], cutoff),
        ).fetchone()["n"]
        if pending >= m.PENDING_ORDER_LIMIT:
            c.rollback()
            raise HTTPException(status_code=429, detail="未支付订单过多,请先完成或稍后再试")
        c.execute(
            "INSERT INTO orders(order_no, user_id, goods_id, amount_fen, currency, amount_minor, status, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (order_no, u["user_id"], g["id"], amount_minor if currency == "CNY" else g["priceFen"],
             currency, amount_minor, "PENDING", ts),
        )
        c.commit()
    pay_url = None if m.PAYMENT_PROVIDER == "mock" else _create_cashier(order_no, g, currency, amount_minor)
    return {
        "orderNo": order_no,
        "payUrl": pay_url,
        "amountFen": g["priceFen"],
        "currency": currency,
        "amountMinor": amount_minor,
        "credits": paid_credits + bonus_credits,
    }


@router.get("/billing/orders/{order_no}")
def query_order(order_no: str, u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    with closing(m.db()) as c:
        o = c.execute("SELECT * FROM orders WHERE order_no=? AND user_id=?", (order_no, u["user_id"])).fetchone()
        if o is None:
            raise HTTPException(status_code=404, detail="订单不存在")
        granted = 0
        status = o["status"]
        if status == "PENDING" and m.PAYMENT_PROVIDER == "mock":
            granted = _settle(c, o)
            c.commit()
            status = "PAID"
            if granted == 0:
                _p, _gf = _goods_credits(m.GOODS_BY_ID[o["goods_id"]], _normalize_currency(o["currency"] or "CNY"))
                granted = _p + _gf
        elif status == "PAID":
            g = m.GOODS_BY_ID[o["goods_id"]]
            paid, gift = _goods_credits(g, _normalize_currency(o["currency"] or "CNY"))
            granted = paid + gift
    return {"orderNo": order_no, "status": status, "credits": granted}


@router.post("/billing/webhook/{provider}")
async def payment_webhook(provider: str, request: Request) -> JSONResponse:
    m = _core()
    if provider == "stripe" and m.PAYMENT_PROVIDER == "stripe":
        return await _stripe_webhook(request)
    raise HTTPException(status_code=501, detail=f"webhook for '{provider}' not implemented")


def _stripe_verify_sig(payload: bytes, sig_header: str, secret: str) -> bool:
    try:
        pairs = [p.split("=", 1) for p in sig_header.split(",") if "=" in p]
        ts = next((v for k, v in pairs if k.strip() == "t"), "").strip()
        v1_sigs = [v.strip() for k, v in pairs if k.strip() == "v1" and v.strip()]
        if not ts or not v1_sigs:
            return False
        if abs(int(time.time()) - int(ts)) > 300:
            return False
        signed = ts.encode() + b"." + payload
        expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
        return any(hmac.compare_digest(expected, sig) for sig in v1_sigs)
    except Exception:
        return False


async def _stripe_webhook(request: Request) -> JSONResponse:
    m = _core()
    secret = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
    if not secret:
        raise HTTPException(status_code=503, detail="stripe webhook not configured")
    payload = await request.body()
    if not _stripe_verify_sig(payload, request.headers.get("stripe-signature", ""), secret):
        raise HTTPException(status_code=400, detail="invalid signature")
    try:
        event = json.loads(payload.decode("utf-8"))
    except Exception as e:
        raise HTTPException(status_code=400, detail="invalid payload") from e
    if event.get("type") != "checkout.session.completed":
        return JSONResponse({"ok": True, "ignored": event.get("type")})
    obj = (event.get("data") or {}).get("object") or {}
    if obj.get("payment_status") not in (None, "paid", "no_payment_required"):
        return JSONResponse({"ok": True, "unpaid": obj.get("payment_status")})
    order_no = (obj.get("metadata") or {}).get("order_no") or obj.get("client_reference_id")
    if not order_no:
        return JSONResponse({"ok": True, "no_order": True})
    with closing(m.db()) as c:
        o = c.execute("SELECT * FROM orders WHERE order_no=?", (order_no,)).fetchone()
        if o is not None and o["status"] == "PENDING":
            paid_minor = obj.get("amount_total")
            paid_cur = str(obj.get("currency") or "").upper()
            if paid_minor is not None and (
                int(paid_minor) != int(o["amount_minor"] or 0)
                or paid_cur != _normalize_currency(o["currency"] or "CNY")
            ):
                return JSONResponse({"ok": True, "amount_mismatch": True})
            _settle(c, o)
            c.commit()
    return JSONResponse({"ok": True})


@router.get("/pay/success")
def pay_success() -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><meta charset=utf-8><title>支付成功</title>"
        "<body style='font-family:sans-serif;text-align:center;padding-top:20vh'>"
        "<h2>✅ 支付成功</h2><p>积分 / 会员将自动到账,请返回 App 查看余额。</p></body>"
    )


@router.get("/pay/cancel")
def pay_cancel() -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><meta charset=utf-8><title>已取消</title>"
        "<body style='font-family:sans-serif;text-align:center;padding-top:20vh'>"
        "<h2>支付已取消</h2><p>可返回 App 重试。</p></body>"
    )


@router.post("/billing/subscription/renew")
def subscription_renew(u: sqlite3.Row = Depends(_actor_dep)) -> dict[str, Any]:
    m = _core()
    if m.PAYMENT_PROVIDER != "mock":
        raise HTTPException(status_code=403, detail="订阅续费只能由支付回调触发")
    gid = u["sub_goods_id"]
    if not gid or gid not in m.GOODS_BY_ID or m.GOODS_BY_ID[gid]["kind"] != "subscription":
        raise HTTPException(status_code=400, detail="无有效订阅")
    g = m.GOODS_BY_ID[gid]
    uid = u["user_id"]
    paid = int(g["credits"])
    gift = int(g.get("bonusCredits", 0))
    ts = m.now_ms()
    ref = f"renew_{ts}"
    with closing(m.db()) as c:
        c.execute("BEGIN IMMEDIATE")
        if m.PAYMENT_PROVIDER == "mock":
            m._grant_free(c, uid, paid, source="sub_renew", detail=f"订阅续费 {g['title']}", ref_id=ref)
        else:
            c.execute("UPDATE users SET credits = credits + ? WHERE user_id = ?", (paid, uid))
            m._record_credit_txn(c, uid, paid, source="sub_renew", detail=f"订阅续费 {g['title']}", ref_id=ref)
        if gift > 0:
            cur_month = m._this_month()
            c.execute(
                "UPDATE users SET gift_credits = CASE WHEN gift_month = ? THEN gift_credits + ? ELSE ? END, "
                "gift_month = ? WHERE user_id = ?",
                (cur_month, gift, gift, cur_month, uid),
            )
        cur = m._user(c, uid)
        base = max(cur["member_expire_at"], ts)
        cap = ts + m.MEMBER_MAX_DAYS * 24 * 3600 * 1000
        new_exp = min(base + m.MEMBERSHIP_DAYS * 24 * 3600 * 1000, cap)
        c.execute("UPDATE users SET member_expire_at = ? WHERE user_id = ?", (new_exp, uid))
        c.commit()
    return {"ok": True, "goodsId": gid, "paidCredits": paid, "giftCredits": gift, "memberDays": m.MEMBERSHIP_DAYS}


_file_sha256_cache: dict[str, tuple[int, int, str]] = {}


def _file_sha256(path: str) -> str:
    abs_path = os.path.abspath(path)
    st = os.stat(abs_path)
    cached = _file_sha256_cache.get(abs_path)
    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    h = hashlib.sha256()
    with open(abs_path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    digest = h.hexdigest()
    if len(_file_sha256_cache) >= 64:
        _file_sha256_cache.pop(next(iter(_file_sha256_cache)), None)
    _file_sha256_cache[abs_path] = (st.st_mtime_ns, st.st_size, digest)
    return digest


@router.get("/downloads/shizuku/latest")
def shizuku_latest(request: Request) -> dict[str, Any]:
    m = _core()
    exists = os.path.isfile(m.SHIZUKU_APK_PATH)
    info: dict[str, Any] = {
        "name": "Shizuku",
        "packageName": "moe.shizuku.privileged.api",
        "version": m.SHIZUKU_VERSION,
        "available": exists,
        "sourceUrl": m.SHIZUKU_SOURCE_URL,
        "licenseUrl": m.SHIZUKU_LICENSE_URL,
    }
    if not exists:
        info["detail"] = "Shizuku APK is not configured on this server"
        return info
    st = os.stat(m.SHIZUKU_APK_PATH)
    info.update(
        {
            "downloadUrl": str(request.url_for("download_shizuku_apk")),
            "sizeBytes": st.st_size,
            "sha256": _file_sha256(m.SHIZUKU_APK_PATH),
        }
    )
    return info


@router.get("/downloads/shizuku.apk", name="download_shizuku_apk")
def download_shizuku_apk() -> FileResponse:
    m = _core()
    if not os.path.isfile(m.SHIZUKU_APK_PATH):
        raise HTTPException(status_code=404, detail="Shizuku APK is not configured")
    return FileResponse(
        m.SHIZUKU_APK_PATH,
        media_type="application/vnd.android.package-archive",
        filename="Shizuku.apk",
    )


def _normalize_cert_sha256(value: str | None) -> str:
    return re.sub(r"[^0-9a-f]", "", (value or "").lower())


def _text_setting(inline: str, path: str) -> str:
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            pass
    return inline


def _client_needs_reinstall(client_cert: str | None) -> bool:
    m = _core()
    cert = _normalize_cert_sha256(client_cert)
    if not cert:
        return True
    return bool(m.APP_UPDATE_SIGNING_CERT_SHA256) and cert != m.APP_UPDATE_SIGNING_CERT_SHA256


@router.get("/app/latest")
def app_latest(request: Request, cert: str | None = None) -> dict[str, Any]:
    m = _core()
    if m.APP_UPDATE_VERSION_CODE <= 0 or not os.path.isfile(m.APP_UPDATE_APK_PATH):
        return {"versionCode": 0, "versionName": "", "url": "", "notes": "", "force": False}
    notes = _text_setting(m.APP_UPDATE_NOTES, m.APP_UPDATE_NOTES_FILE)
    force = m.APP_UPDATE_FORCE
    key_change_notes = _text_setting(m.APP_UPDATE_KEY_CHANGE_NOTES, m.APP_UPDATE_KEY_CHANGE_NOTES_FILE)
    if key_change_notes and _client_needs_reinstall(cert):
        notes, force = key_change_notes, False
    return {
        "versionCode": m.APP_UPDATE_VERSION_CODE,
        "versionName": m.APP_UPDATE_VERSION_NAME or f"v{m.APP_UPDATE_VERSION_CODE}",
        "url": str(request.url_for("download_app_apk")),
        "notes": notes,
        "force": force,
        "signingCertSha256": m.APP_UPDATE_SIGNING_CERT_SHA256,
    }


@router.get("/app/latest.apk", name="download_app_apk")
def download_app_apk() -> FileResponse:
    m = _core()
    if not os.path.isfile(m.APP_UPDATE_APK_PATH):
        raise HTTPException(status_code=404, detail="update APK is not configured")
    return FileResponse(
        m.APP_UPDATE_APK_PATH,
        media_type="application/vnd.android.package-archive",
        filename="octopus-update.apk",
    )
