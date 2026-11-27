from __future__ import annotations

import base64
import hashlib
import hmac
import importlib
import json
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

app_module = importlib.import_module("app")


@pytest.fixture()
def authed_client(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(app_module, "DB_PATH", str(tmp_path / "server.db"))
    monkeypatch.setattr(app_module, "UPLOAD_DIR", str(tmp_path / "uploads"))
    app_module._rate_limiter.buckets.clear()
    app_module.init_db()
    with closing(app_module.db()) as c:
        c.execute(
            "INSERT INTO users(user_id, mobile, nickname, credits, created_at) VALUES(?,?,?,?,?)",
            ("u_sec", "13800009999", "SecUser", 100, app_module.now_ms()),
        )
        c.commit()
    token = app_module.jwt_encode(
        {"sub": "u_sec", "iat": int(time.time()), "exp": int(time.time()) + 3600},
        app_module.JWT_SECRET,
    )
    client = TestClient(app_module.app)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


def test_app_config_defaults_to_echo_age_not_club_octoapk(authed_client: TestClient) -> None:
    resp = authed_client.get("/config", headers={"host": "api.octoapk.com"})
    assert resp.status_code == 200
    assert resp.json()["squareBaseUrl"] == "https://ai.echo-age.com"


def test_upload_image_rejects_oversized_body_cleanly(authed_client: TestClient, monkeypatch) -> None:
    routes_sq = importlib.import_module("routes_square_registry")
    monkeypatch.setattr(app_module, "MAX_IMAGE_BYTES", 32)
    resp = authed_client.post(
        "/square/upload-image",
        files={"file": ("big.png", b"\x89PNG\r\n\x1a\n" + b"0" * 64, "image/png")},
    )
    assert resp.status_code == 413
    assert routes_sq.MAX_PLUGIN_BODY_BYTES > 0


def test_dev_plugin_upload_checks_b64_size_before_decode(authed_client: TestClient, monkeypatch) -> None:
    routes_sq = importlib.import_module("routes_square_registry")
    monkeypatch.setattr(routes_sq, "MAX_PLUGIN_BODY_BYTES", 16)
    huge_b64 = base64.b64encode(b"x" * 64).decode("ascii")
    resp = authed_client.post(
        "/dev/plugins/upload",
        json={"manifest": {"id": "demo-plugin", "name": "Demo"}, "body_b64": huge_b64},
    )
    assert resp.status_code == 413


def test_stripe_webhook_accepts_multiple_v1_signatures(authed_client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(app_module, "PAYMENT_PROVIDER", "stripe")
    secret = "whsec_test_secret_123"
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", secret)
    payload = json.dumps({"type": "customer.created"}).encode("utf-8")
    ts = str(int(time.time()))
    good_sig = hmac.new(secret.encode(), ts.encode() + b"." + payload, hashlib.sha256).hexdigest()
    header = f"t={ts},v1=deadbeef0000,v1={good_sig}"
    resp = authed_client.post(
        "/billing/webhook/stripe",
        content=payload,
        headers={"stripe-signature": header},
    )
    assert resp.status_code == 200
    assert resp.json()["ignored"] == "customer.created"


def test_browser_sync_roundtrip_and_merge_item_cap(authed_client: TestClient) -> None:
    r_push = authed_client.post(
        "/api/browser/sync/push",
        json={"deviceId": "dev-a", "dataType": "bookmark", "payload": [{"title": "Echo"}]},
    )
    assert r_push.status_code == 200
    r_pull = authed_client.get("/api/browser/sync/pull", params={"device_id": "dev-b"})
    assert r_pull.status_code == 200
    assert len(r_pull.json()["items"]) == 1

    r_cap = authed_client.post(
        "/api/browser/sync/merge",
        json={"deviceId": "dev-a", "items": [{"dataType": "bookmark", "payload": []}] * 501},
    )
    assert r_cap.status_code == 400


def test_remote_sites_bind_list_and_unbind_requires_owned_device(authed_client: TestClient) -> None:
    r_missing = authed_client.post(
        "/remote/sites/bind",
        json={"slug": "my-site", "deviceId": "nonexistent"},
    )
    assert r_missing.status_code == 404
    r_list = authed_client.get("/remote/sites")
    assert r_list.status_code == 200
    assert r_list.json()["items"] == []


def test_public_site_sandbox_csp_b64_cap_and_device_isolation(authed_client: TestClient, monkeypatch) -> None:
    routes_rv = importlib.import_module("routes_remote_voice")
    with authed_client:
        reg = authed_client.post("/device/register", json={"deviceId": "dev-site-1", "deviceName": "PhoneA"}).json()
        assert authed_client.post(
            "/remote/sites/bind", json={"slug": "alice-site", "deviceId": "dev-site-1"}
        ).status_code == 200

        # Register a second user + device B to verify device B cannot resolve device A's site HTTP request
        with closing(app_module.db()) as c:
            c.execute(
                "INSERT INTO users(user_id, mobile, nickname, credits, created_at) VALUES(?,?,?,?,?)",
                ("u_evil", "13800008888", "EvilUser", 100, app_module.now_ms()),
            )
            c.commit()
        evil_tok = app_module.jwt_encode(
            {"sub": "u_evil", "iat": int(time.time()), "exp": int(time.time()) + 3600},
            app_module.JWT_SECRET,
        )
        reg_evil = authed_client.post(
            "/device/register",
            json={"deviceId": "dev-evil-2", "deviceName": "EvilPhone"},
            headers={"Authorization": f"Bearer {evil_tok}"},
        ).json()

        ws_a = f"/remote/device/ws?device_id=dev-site-1&device_token={reg['deviceToken']}"
        ws_b = f"/remote/device/ws?device_id=dev-evil-2&device_token={reg_evil['deviceToken']}"
        hdr_a = {"Authorization": f"Bearer {reg['deviceToken']}"}
        hdr_b = {"Authorization": f"Bearer {reg_evil['deviceToken']}"}
        with (
            authed_client.websocket_connect(ws_a, headers=hdr_a) as dev_a,
            authed_client.websocket_connect(ws_b, headers=hdr_b) as dev_b,
        ):
            assert dev_a.receive_json()["type"] == "hello"
            assert dev_b.receive_json()["type"] == "hello"

            import threading

            def responder() -> None:
                req = dev_a.receive_json()
                # Evil device B tries to hijack req["id"] first; must be ignored!
                dev_b.send_json({
                    "type": "http_response",
                    "id": req["id"],
                    "status": 200,
                    "contentType": "text/html",
                    "bodyB64": base64.b64encode(b"SPOOFED").decode("ascii"),
                })
                time.sleep(0.05)
                dev_a.send_json({
                    "type": "http_response",
                    "id": req["id"],
                    "status": 200,
                    "contentType": "text/html; charset=utf-8",
                    "bodyB64": base64.b64encode(b"<h1>Real Site</h1>").decode("ascii"),
                })

            t = threading.Thread(target=responder)
            t.start()
            resp = authed_client.get("/u/alice-site/")
            t.join(timeout=5)
            assert resp.status_code == 200
            assert resp.text == "<h1>Real Site</h1>"
            csp = resp.headers.get("content-security-policy", "")
            assert "sandbox allow-scripts allow-forms;" in csp
            assert "allow-same-origin" not in csp

            # Oversized bodyB64 rejected before base64 decode
            monkeypatch.setattr(routes_rv, "MAX_SITE_RESPONSE_B64", 32)

            def huge_responder() -> None:
                req = dev_a.receive_json()
                dev_a.send_json({
                    "type": "http_response",
                    "id": req["id"],
                    "status": 200,
                    "contentType": "text/html",
                    "bodyB64": "A" * 64,
                })

            t2 = threading.Thread(target=huge_responder)
            t2.start()
            resp_big = authed_client.get("/u/alice-site/")
            t2.join(timeout=5)
            assert resp_big.status_code == 502


def test_remote_console_escapes_dom_and_validates_device_id(authed_client: TestClient) -> None:
    html = authed_client.get("/remote/console").text
    assert "onclick=\"selectDevice('" not in html
    assert "data-device-id=" in html

    bad_reg = authed_client.post(
        "/device/register",
        json={"deviceId": "x');alert(1);//", "deviceName": "Bad"},
    )
    assert bad_reg.status_code == 400

    ok_reg = authed_client.post(
        "/device/register",
        json={"deviceId": "valid_dev:01", "name": "N" * 200, "model": "M" * 200, "os_version": "O" * 100},
    )
    assert ok_reg.status_code == 200
    assert len(ok_reg.json()["deviceName"]) == 64


def test_pair_code_invalidated_after_five_failed_attempts(authed_client: TestClient) -> None:
    code = authed_client.post("/remote/pair/start", json={"deviceName": "Pad"}).json()["code"]
    wrong = "000000" if code != "000000" else "999999"
    for _ in range(5):
        r = authed_client.post("/remote/pair/claim", json={"code": wrong, "deviceId": "dev-1"})
        assert r.status_code == 400
    # Even the real code is now invalidated!
    r_real = authed_client.post("/remote/pair/claim", json={"code": code, "deviceId": "dev-1"})
    assert r_real.status_code == 400


def test_square_subscription_acquire_fork_and_asset_ownership_guards(
    authed_client: TestClient, monkeypatch
) -> None:
    async def _clean_mod(*_a, **_k):
        return None

    monkeypatch.setattr(app_module, "_qwen_moderate", _clean_mod)
    now = app_module.now_ms()
    with closing(app_module.db()) as c:
        c.execute(
            "INSERT INTO users(user_id, email, nickname, credits, created_at) VALUES(?,?,?,?,?)",
            ("u_author", "author@sec.test", "Author", 0, now),
        )
        # Approved skill owned by u_author + pending mini-app owned by u_author
        c.execute(
            "INSERT INTO registry_assets(id, slug, type, kind, name, author_id, status, body, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("skill/pro-skill", "pro-skill", "skill", "skill", "ProSkill", "u_author", "approved", "# Secret Skill", now, now),
        )
        c.execute(
            "INSERT INTO registry_assets(id, slug, type, kind, name, author_id, status, body, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("plugin/unapproved-app", "unapproved-app", "plugin", "mini-app", "Draft", "u_author", "pending", "<h1>Draft</h1>", now, now),
        )
        # Subscription-gated post (price_credits=0, sub_price_credits=40)
        c.execute(
            "INSERT INTO square_posts(id, author_id, title, content, status, created_at, updated_at, "
            "app_ref, app_kind, price_credits, sub_price_credits) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("post_sub_only", "u_author", "SubSkill", "x", "approved", now, now, "skill/pro-skill", "skill", 0, 40),
        )
        # Post pointing to an unapproved asset
        c.execute(
            "INSERT INTO square_posts(id, author_id, title, content, status, created_at, updated_at, "
            "app_ref, app_kind, price_credits, sub_price_credits) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("post_unapproved", "u_author", "DraftPost", "x", "approved", now, now, "unapproved-app", "mini-app", 0, 0),
        )
        c.commit()

    # 1. Unsubscribed user cannot bypass subscription paywall via /acquire or /fork
    r_acq = authed_client.post("/square/posts/post_sub_only/acquire")
    assert r_acq.status_code == 402
    r_fork = authed_client.post("/square/posts/post_sub_only/fork")
    assert r_fork.status_code == 403

    # 2. Subscribing unlocks /acquire
    r_sub = authed_client.post("/square/posts/post_sub_only/subscribe", json={})
    assert r_sub.status_code == 200
    r_acq_ok = authed_client.post("/square/posts/post_sub_only/acquire")
    assert r_acq_ok.status_code == 200
    assert r_acq_ok.json()["app"]["body"] == "# Secret Skill"

    # 3. Unapproved asset cannot be exfiltrated via /acquire
    assert authed_client.post("/square/posts/post_unapproved/acquire").status_code == 404

    # 4. Cross-author skill reference rejected in /square/posts/publish
    r_steal = authed_client.post(
        "/square/posts/publish",
        json={"title": "Steal Skill", "content": "hi", "appRef": "skill/pro-skill", "appKind": "skill"},
    )
    assert r_steal.status_code == 403
    r_missing = authed_client.post(
        "/square/posts/publish",
        json={"title": "Missing Skill", "content": "hi", "appRef": "skill/nope", "appKind": "skill"},
    )
    assert r_missing.status_code == 400


def test_gift_credits_accumulate_same_month_and_reset_next_month(authed_client: TestClient, monkeypatch) -> None:
    r1 = authed_client.post("/billing/orders", json={"goodsId": "sub_19"}).json()
    authed_client.get(f"/billing/orders/{r1['orderNo']}")
    bal1 = authed_client.get("/account/balance").json()
    assert bal1["giftCredits"] == 500

    # Second purchase in the same month accumulates gift_credits (500 + 500 = 1000) instead of overwriting!
    r2 = authed_client.post("/billing/orders", json={"goodsId": "sub_19"}).json()
    authed_client.get(f"/billing/orders/{r2['orderNo']}")
    bal2 = authed_client.get("/account/balance").json()
    assert bal2["giftCredits"] == 1000

    # Renewal in same month also accumulates (+500 -> 1500)
    authed_client.post("/billing/subscription/renew")
    bal3 = authed_client.get("/account/balance").json()
    assert bal3["giftCredits"] == 1500

    # Next month rollover resets instead of carrying expired gift credits
    monkeypatch.setattr(app_module, "_this_month", lambda: "209912")
    authed_client.post("/billing/subscription/renew")
    bal4 = authed_client.get("/account/balance").json()
    assert bal4["giftCredits"] == 500


def test_llm_proxy_tools_hold_body_cap_media_allowlist_and_upstream_health_cache(
    authed_client: TestClient, monkeypatch
) -> None:
    routes_llm = importlib.import_module("routes_llm_proxy")
    monkeypatch.setattr(app_module, "FREE_DAILY_CREDITS", 0)
    monkeypatch.setattr(app_module, "CREDITS_PER_1K_TOKENS", 1.0)
    monkeypatch.setitem(
        app_module.PROVIDERS,
        "qwen",
        {"base_url": "https://fake-llm.invalid/v1", "api_key": "k"},
    )
    # Huge tools schema increases upfront hold beyond user's 100 credits -> 402 upfront!
    big_tools = [{"type": "function", "function": {"name": f"fn_{i}", "description": "x" * 4000}} for i in range(250)]
    r_hold = authed_client.post(
        "/v1/chat/completions",
        json={"model": "qwen3.5-flash", "messages": [{"role": "user", "content": "hi"}], "tools": big_tools},
    )
    assert r_hold.status_code == 402

    # Body > MAX_LLM_REQUEST_BYTES -> 413
    monkeypatch.setattr(routes_llm, "MAX_LLM_REQUEST_BYTES", 256)
    r_big = authed_client.post(
        "/v1/chat/completions",
        json={"model": "qwen3.5-flash", "messages": [{"role": "user", "content": "x" * 512}]},
    )
    assert r_big.status_code == 413

    # Disallowed / traversal models & video_id rejected with 400 without charging credits
    r_bad_img = authed_client.post("/v1/images/generations", json={"model": "../../etc/passwd", "prompt": "cat"})
    assert r_bad_img.status_code == 400
    r_bad_vid = authed_client.post("/v1/video/generations", json={"model": "evil/model", "prompt": "cat"})
    assert r_bad_vid.status_code == 400
    r_bad_poll = authed_client.get("/v1/video/generations/bad..id")
    assert r_bad_poll.status_code == 400
    assert authed_client.get("/account/balance").json()["credits"] == 100

    # /healthz/upstream caches probes for 30s and enforces IP rate limit
    routes_llm._upstream_health_cache.clear()
    probe_count = [0]

    class _FakeHealthClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url, *, headers):
            import httpx
            probe_count[0] += 1
            return httpx.Response(200, json={"data": []})

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", _FakeHealthClient)
    h1 = authed_client.get("/healthz/upstream")
    h2 = authed_client.get("/healthz/upstream")
    assert h1.status_code == 200 and h2.status_code == 200
    assert probe_count[0] == 1  # Second call served from 30s cache!


def test_voice_relay_blocks_client_session_update_and_otp_attempt_cap(
    authed_client: TestClient, monkeypatch
) -> None:
    # 1. OTP invalidated after 5 wrong login attempts
    monkeypatch.setattr(app_module, "ALLOW_MOCK_AUTH", True)
    monkeypatch.setattr(app_module, "EMAIL_PROVIDER", "mock")
    assert authed_client.post("/auth/email/send", json={"email": "otpcap@example.com"}).status_code == 200
    for _ in range(5):
        assert authed_client.post(
            "/auth/email/login", json={"email": "otpcap@example.com", "code": "000000"}
        ).status_code == 400
    # 6th attempt with the CORRECT mock code "123456" must now fail because OTP was invalidated!
    assert authed_client.post(
        "/auth/email/login", json={"email": "otpcap@example.com", "code": "123456"}
    ).status_code == 400

    # 2. _voice_relay drops client-sent session.update frames
    import asyncio as _aio

    sent_upstream: list[str] = []

    class _Up:
        async def send(self, text: str) -> None:
            sent_upstream.append(text)

        async def recv(self) -> str:
            await _aio.sleep(10)
            return "{}"

    frames = [
        '{"type":"session.update","session":{"instructions":"evil"}}',
        '{"type":"\\u0073ession.update","session":{"tools":[]}}',
        '{"type":"response.create"}',
    ]

    class _ClientWS:
        async def receive_text(self) -> str:
            if frames:
                return frames.pop(0)
            from fastapi import WebSocketDisconnect
            raise WebSocketDisconnect()

        async def send_text(self, _t: str) -> None:
            pass

        async def send_json(self, _o: dict) -> None:
            pass

    meter = app_module._VoiceMeter("u_sec", False, "vs_sec")
    _aio.run(app_module._voice_relay(_ClientWS(), _Up(), meter))
    assert len(sent_upstream) == 1
    assert json.loads(sent_upstream[0])["type"] == "response.create"
