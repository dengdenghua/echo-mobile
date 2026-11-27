"""OpenAI-compatible LLM/image/video proxy routes and health endpoints."""

from __future__ import annotations

import asyncio
import json
import math
import re
import secrets
import sqlite3
import time
from contextlib import closing
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

router = APIRouter()

MAX_LLM_REQUEST_BYTES = 2 * 1024 * 1024
UPSTREAM_HEALTH_TTL_S = 30.0
_SAFE_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_SAFE_TASK_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
ALLOWED_IMAGE_MODELS = {
    "agnes-image-2.1-flash",
    "agnes-image-2.0",
    "wanx2.1-t2i-turbo",
    "wanx2.1-t2i-plus",
    "wanx-v1",
}
ALLOWED_VIDEO_MODELS = {
    "agnes-video-v2.0",
    "agnes-video-v1.0",
    "wanx2.1-t2v-turbo",
    "wanx2.1-t2v-plus",
}
_upstream_health_cache: dict[Any, tuple[float, dict[str, Any]]] = {}


def _estimate_prompt_tokens(body: dict[str, Any]) -> int:
    total_chars = 0
    for msg in (body.get("messages") or []):
        if not isinstance(msg, dict):
            continue
        content = msg.get("content", "")
        if isinstance(content, str):
            total_chars += len(content)
        elif content is not None:
            total_chars += len(json.dumps(content, ensure_ascii=False, separators=(",", ":")))
        if msg.get("tool_calls"):
            total_chars += len(json.dumps(msg["tool_calls"], ensure_ascii=False, separators=(",", ":")))
    for schema_key in ("tools", "functions"):
        val = body.get(schema_key)
        if val:
            total_chars += len(json.dumps(val, ensure_ascii=False, separators=(",", ":")))
    return total_chars // 4


from app import actor as _actor_dep

def _core() -> Any:
    import app as _m

    return _m


def _agnes_upstream() -> tuple[str, str]:
    prov = _core().PROVIDERS.get("agnes", {})
    base, key = (prov.get("base_url") or "").rstrip("/"), prov.get("api_key") or ""
    if not base or not key:
        raise HTTPException(status_code=503, detail="生图/生视频上游未配置")
    return base, key


def _charge_media(u: sqlite3.Row, cost: int, source: str, ref_id: str) -> int:
    m = _core()
    unlimited = (u["email"] or "").strip().lower() in m.UNLIMITED_EMAILS
    is_member = u["member_expire_at"] > m.now_ms()
    if unlimited or is_member or cost <= 0:
        return 0
    if not m._reserve_credits(u["user_id"], cost, source=source, ref_id=ref_id):
        raise HTTPException(status_code=402, detail="积分不足,请充值或开通会员")
    return cost


def _refund_media(user_id: str, charged: int, ref_id: str) -> None:
    if charged <= 0:
        return
    m = _core()
    with closing(m.db()) as c:
        c.execute("UPDATE users SET credits = credits + ? WHERE user_id = ?", (charged, user_id))
        m._record_credit_txn(c, user_id, charged, source="media_refund", detail="生成失败退款", ref_id=ref_id)
        c.commit()


def _log_media(user_id: str, kind: str, model: str, credits: int, ref_id: str) -> None:
    m = _core()
    try:
        with closing(m.db()) as c:
            c.execute(
                "INSERT INTO media_log(user_id, kind, model, credits, ref_id, ts) VALUES(?,?,?,?,?,?)",
                (user_id, kind, model, credits, ref_id, m.now_ms()),
            )
            c.commit()
    except Exception:  # noqa: BLE001 — 统计流水写失败不该让生成接口报错
        pass


def _record_video_task(user_id: str, data: Any, ref_id: str) -> None:
    if not isinstance(data, dict):
        return
    ids = {
        str(data.get(k)).strip()
        for k in ("video_id", "id", "task_id")
        if isinstance(data.get(k), (str, int)) and str(data.get(k)).strip()
    }
    if not ids:
        return
    m = _core()
    ts = m.now_ms()
    with closing(m.db()) as c:
        for vid in ids:
            c.execute(
                "INSERT OR IGNORE INTO video_tasks(video_id, user_id, provider, ref_id, created_at) "
                "VALUES(?,?,?,?,?)",
                (vid, user_id, "agnes", ref_id, ts),
            )
        c.commit()


def _video_task_owned(user_id: str, video_id: str) -> bool:
    with closing(_core().db()) as c:
        return (
            c.execute(
                "SELECT 1 FROM video_tasks WHERE video_id = ? AND user_id = ?",
                (video_id, user_id),
            ).fetchone()
            is not None
        )


@router.get("/v1/models")
def list_models() -> dict[str, Any]:
    return {
        "object": "list",
        "data": [
            {
                "id": mod["id"],
                "object": "model",
                "owned_by": "octopus",
                "display_name": mod.get("display_name", mod["id"]),
                "tier": mod.get("tier", ""),
                "multiplier": float(mod.get("multiplier", 1.0)),
                "free": float(mod.get("multiplier", 1.0)) <= 0,
                "recommended": bool(mod.get("recommended", False)),
            }
            for mod in _core().MODELS
        ],
    }


@router.post("/v1/chat/completions")
async def chat_completions(body: dict[str, Any], request: Request, u: sqlite3.Row = Depends(_actor_dep)) -> Any:
    m = _core()
    m.rate_limit(f"chat:{u['user_id']}", 60, 60)

    cl_hdr = request.headers.get("content-length")
    if cl_hdr and cl_hdr.isdigit() and int(cl_hdr) > MAX_LLM_REQUEST_BYTES:
        raise HTTPException(status_code=413, detail="请求体过大(上限 2MB)")
    serialized_size = len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if serialized_size > MAX_LLM_REQUEST_BYTES:
        raise HTTPException(status_code=413, detail="请求体过大(上限 2MB)")

    model, spec = m._resolve_model(body.get("model"))
    mult = float(spec.get("multiplier", 1.0))
    prov = m.PROVIDERS.get(spec.get("provider", "qwen"), {})
    base, key = prov.get("base_url") or "", prov.get("api_key") or ""
    if not base or not key:
        raise HTTPException(status_code=503, detail=f"模型 {model} 的上游未配置")
    url = f"{base}/chat/completions"
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    user_id = u["user_id"]
    unlimited = (u["email"] or "").strip().lower() in m.UNLIMITED_EMAILS
    request_id = "req_" + secrets.token_hex(8)

    import httpx

    req_max = body.get("max_tokens")
    max_out = min(req_max, m.MAX_OUTPUT_TOKENS) if isinstance(req_max, int) and req_max > 0 else m.MAX_OUTPUT_TOKENS

    req_n = body.get("n")
    n = min(req_n, m.MAX_COMPLETIONS) if isinstance(req_n, int) and req_n > 0 else 1

    prompt_est = _estimate_prompt_tokens(body)
    hold = 0 if unlimited else max(1, math.ceil((prompt_est + max_out * n) / 1000 * m.CREDITS_PER_1K_TOKENS * mult))
    if unlimited:
        reserved = {"gift": 0, "daily": 0, "paid": 0}
    else:
        reserved = await m._run_sync(lambda: m._reserve_usage_credits(user_id, hold, ref_id=request_id))
    if reserved is None:
        raise HTTPException(status_code=402, detail="积分不足,请充值")

    def _settle(tin: int, tout: int) -> None:
        m._reconcile_usage(user_id, model, tin, tout, mult, hold, free=unlimited,
                           ref_id=request_id, reserved=reserved)

    try:
        _user_msgs = [msg for msg in (body.get("messages") or [])
                      if isinstance(msg, dict) and msg.get("role") == "user"]
        if _user_msgs and len(_user_msgs) <= 1:
            _c = _user_msgs[-1].get("content")
            _txt = _c if isinstance(_c, str) else json.dumps(_c, ensure_ascii=False)
            m._fire_bg(m._tag_intent(user_id, _txt))
    except Exception:  # noqa: BLE001 — 打标签调度失败不影响聊天
        pass

    if not bool(body.get("stream")):
        payload = dict(body)
        payload["model"] = model
        payload["max_tokens"] = max_out
        payload["n"] = n
        payload.pop("best_of", None)
        try:
            async with httpx.AsyncClient(timeout=120) as client:
                resp = await client.post(url, headers=headers, json=payload)
        except Exception:  # noqa: BLE001 — 上游请求异常,全额退还预扣
            await m._run_sync(_settle, 0, 0)
            raise HTTPException(status_code=502, detail="上游模型请求失败")
        data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        if resp.status_code >= 400:
            await m._run_sync(_settle, 0, 0)
            return JSONResponse(status_code=resp.status_code,
                                content={"error": {"message": "upstream error", "status": resp.status_code}})
        usage = (data or {}).get("usage", {}) or {}
        if usage:
            await m._run_sync(_settle, int(usage.get("prompt_tokens", 0) or 0), int(usage.get("completion_tokens", 0) or 0))
        else:
            await m._run_sync(_settle, prompt_est, 0)
        return JSONResponse(content=data)

    payload = dict(body)
    payload["model"] = model
    payload["max_tokens"] = max_out
    payload["n"] = n
    payload.pop("best_of", None)
    payload["stream"] = True
    opts = payload.get("stream_options")
    payload["stream_options"] = {**opts, "include_usage": True} if isinstance(opts, dict) else {"include_usage": True}

    async def _gen() -> Any:
        captured: dict[str, Any] = {}
        out_chars = 0
        settled = False
        try:
            stream_timeout = httpx.Timeout(connect=15.0, read=180.0, write=30.0, pool=15.0)
            async with httpx.AsyncClient(timeout=stream_timeout) as client:
                async with client.stream("POST", url, headers=headers, json=payload) as r:
                    if r.status_code >= 400:
                        await asyncio.to_thread(_settle, 0, 0)
                        settled = True
                        yield (b"data: " + json.dumps(
                            {"error": {"message": "upstream error", "status": r.status_code}}).encode() + b"\n\n")
                        yield b"data: [DONE]\n\n"
                        return
                    async for line in r.aiter_lines():
                        yield (line + "\n").encode("utf-8")
                        if line.startswith("data:"):
                            chunk = line[5:].strip()
                            if chunk and chunk != "[DONE]":
                                try:
                                    obj = json.loads(chunk)
                                    if isinstance(obj, dict) and obj.get("usage"):
                                        captured["usage"] = obj["usage"]
                                    for ch in (obj.get("choices") or []):
                                        out_chars += len(str((ch.get("delta") or {}).get("content") or ""))
                                except Exception:  # noqa: BLE001
                                    pass
        finally:
            if not settled:
                try:
                    usage = captured.get("usage")
                    if usage:
                        await asyncio.to_thread(
                            _settle, int(usage.get("prompt_tokens", 0) or 0),
                            int(usage.get("completion_tokens", 0) or 0),
                        )
                    elif out_chars > 0:
                        await asyncio.to_thread(_settle, prompt_est, out_chars // 4)
                    else:
                        await asyncio.to_thread(_settle, 0, 0)
                except Exception as e:  # noqa: BLE001
                    print(f"[reconcile-fail] user={user_id} hold={hold}: {type(e).__name__}: {e}")

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@router.post("/v1/images/generations")
async def images_generations(body: dict[str, Any], u: sqlite3.Row = Depends(_actor_dep)) -> Any:
    m = _core()
    m.rate_limit(f"image:{u['user_id']}", 20, 60)
    req_model = str(body.get("model") or m.IMAGE_MODEL).strip()
    allowed_img = ALLOWED_IMAGE_MODELS | {m.IMAGE_MODEL}
    if not _SAFE_MODEL_ID_RE.fullmatch(req_model) or ".." in req_model or req_model not in allowed_img:
        raise HTTPException(status_code=400, detail="不支持或非法的生图模型")
    base, key = m._agnes_upstream()
    ref_id = "img_" + secrets.token_hex(8)
    charged = await m._run_sync(lambda: _charge_media(u, m.IMAGE_CREDITS, "image_gen", ref_id))
    payload = {
        "model": req_model,
        "prompt": str(body.get("prompt") or "")[:4000],
        "n": 1,
        "size": str(body.get("size") or "1024x1024"),
    }
    import httpx
    try:
        async with httpx.AsyncClient(timeout=120) as client:
            resp = await client.post(
                f"{base}/images/generations",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload,
            )
    except Exception:
        await m._run_sync(_refund_media, u["user_id"], charged, ref_id)
        raise HTTPException(status_code=502, detail="生图上游请求失败")
    if resp.status_code >= 400:
        await m._run_sync(_refund_media, u["user_id"], charged, ref_id)
        return JSONResponse(status_code=resp.status_code,
                            content={"error": {"message": "生图失败", "status": resp.status_code}})
    m._fire_bg(asyncio.to_thread(_log_media, u["user_id"], "image", payload["model"], charged, ref_id))
    return JSONResponse(content=resp.json())


@router.post("/v1/video/generations")
async def video_generations(body: dict[str, Any], u: sqlite3.Row = Depends(_actor_dep)) -> Any:
    m = _core()
    m.rate_limit(f"videoday:{u['user_id']}", m.VIDEO_DAILY_QUOTA, 86400)
    m.rate_limit(f"videomin:{u['user_id']}", 1, 60)
    req_model = str(body.get("model") or m.VIDEO_MODEL).strip()
    allowed_vid = ALLOWED_VIDEO_MODELS | {m.VIDEO_MODEL}
    if not _SAFE_MODEL_ID_RE.fullmatch(req_model) or ".." in req_model or req_model not in allowed_vid:
        raise HTTPException(status_code=400, detail="不支持或非法的生视频模型")
    base, key = m._agnes_upstream()
    ref_id = "vid_" + secrets.token_hex(8)
    charged = await m._run_sync(lambda: _charge_media(u, m.VIDEO_CREDITS, "video_gen", ref_id))
    payload = {"model": req_model, "prompt": str(body.get("prompt") or "")[:4000]}
    import httpx
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                f"{base}/video/generations",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload,
            )
    except Exception:
        await m._run_sync(_refund_media, u["user_id"], charged, ref_id)
        raise HTTPException(status_code=502, detail="生视频上游请求失败")
    data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
    if resp.status_code >= 400:
        await m._run_sync(_refund_media, u["user_id"], charged, ref_id)
        busy = resp.status_code == 429 or "rate_limit" in json.dumps(data)
        msg = "视频生成繁忙(每分钟限 1 个),请稍后再试" if busy else "生视频失败"
        return JSONResponse(status_code=resp.status_code,
                            content={"error": {"message": msg, "status": resp.status_code}})
    m._fire_bg(asyncio.to_thread(_log_media, u["user_id"], "video", payload["model"], charged, ref_id))
    await m._run_sync(_record_video_task, u["user_id"], data, ref_id)
    return JSONResponse(content=data)


@router.get("/v1/video/generations/{video_id}")
async def video_poll(video_id: str, u: sqlite3.Row = Depends(_actor_dep)) -> Any:
    m = _core()
    m.rate_limit(f"videopoll:{u['user_id']}", 120, 60)
    if not _SAFE_TASK_ID_RE.fullmatch(video_id) or ".." in video_id:
        raise HTTPException(status_code=400, detail="非法的视频任务 ID")
    if not await m._run_sync(_video_task_owned, u["user_id"], video_id):
        raise HTTPException(status_code=404, detail="视频任务不存在")
    base, key = m._agnes_upstream()
    root = base[:-3] if base.endswith("/v1") else base
    import httpx
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(f"{root}/agnesapi", params={"video_id": video_id},
                                    headers={"Authorization": f"Bearer {key}"})
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=502, detail="查询视频状态失败")
    if resp.status_code >= 400:
        return JSONResponse(status_code=resp.status_code,
                            content={"error": {"message": "查询失败", "status": resp.status_code}})
    return JSONResponse(content=resp.json())


@router.get("/healthz")
def healthz() -> dict[str, Any]:
    m = _core()
    db_ok = False
    db_latency_ms = -1
    try:
        t0 = time.time()
        with closing(m.db()) as c:
            c.execute("SELECT 1").fetchone()
        db_ok = True
        db_latency_ms = int((time.time() - t0) * 1000)
    except Exception:
        pass
    return {
        "status": "ok" if db_ok else "degraded",
        "version": m.app.version,
        "db": "ok" if db_ok else "fail",
        "db_latency_ms": db_latency_ms,
        "uptime_seconds": int(time.time() - m._start_time),
    }


@router.get("/healthz/upstream")
async def healthz_upstream(request: Request) -> dict[str, Any]:
    m = _core()
    m.rate_limit(f"healthz_up:{m.client_ip(request)}", 12, 60)
    cfg_key = tuple(
        (name, str(prov.get("base_url") or ""), bool(prov.get("api_key")))
        for name, prov in sorted(m.PROVIDERS.items())
    )
    now = time.time()
    cached = _upstream_health_cache.get(cfg_key)
    if cached is not None and (now - cached[0]) < UPSTREAM_HEALTH_TTL_S:
        return cached[1]

    results: dict[str, Any] = {}
    import httpx
    for name, prov in m.PROVIDERS.items():
        base, key = (prov.get("base_url") or ""), prov.get("api_key") or ""
        if not base or not key:
            results[name] = {"status": "not_configured"}
            continue
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                resp = await client.get(f"{base}/models", headers={"Authorization": f"Bearer {key}"})
                results[name] = {
                    "status": "ok" if resp.status_code < 500 else "error",
                    "http_status": resp.status_code,
                }
        except Exception as e:
            results[name] = {"status": "error", "error": type(e).__name__}
    all_ok = all(v.get("status") in ("ok", "not_configured") for v in results.values())
    payload = {"status": "ok" if all_ok else "degraded", "upstreams": results}
    if len(_upstream_health_cache) >= 16:
        _upstream_health_cache.clear()
    _upstream_health_cache[cfg_key] = (now, payload)
    return payload
