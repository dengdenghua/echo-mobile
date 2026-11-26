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
