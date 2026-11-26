"""Tests for runtime_backends, ASGI lifespan migration, and router wiring."""

from __future__ import annotations

import asyncio
import importlib
from pathlib import Path
import threading
import time

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

import app as app_module
from runtime_backends import (
    InMemoryRateLimitBackend,
    RemoteRelayHub,
    create_rate_limit_backend,
    enforce_rate_limit,
)


def test_in_memory_rate_limiter_enforces_and_clears(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr(time, "time", lambda: clock[0])

    limiter = InMemoryRateLimitBackend()
    assert limiter.allow("k1", 2, 10.0) == (True, 0)
    assert limiter.allow("k1", 2, 10.0) == (True, 0)
    allowed, retry = limiter.allow("k1", 2, 10.0)
    assert allowed is False
    assert retry >= 1

    with pytest.raises(HTTPException) as exc_info:
        enforce_rate_limit(limiter, "k1", 2, 10.0)
    assert exc_info.value.status_code == 429
    assert int(exc_info.value.headers["Retry-After"]) >= 1

    clock[0] += 11.0
    assert limiter.allow("k1", 2, 10.0) == (True, 0)

    limiter.clear()
    assert limiter.buckets == {}


def test_in_memory_rate_limiter_thread_safe() -> None:
    limiter = InMemoryRateLimitBackend()
    outcomes: list[bool] = []
    lock = threading.Lock()

    def worker() -> None:
        ok, _ = limiter.allow("shared", 5, 60.0)
        with lock:
            outcomes.append(ok)

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert outcomes.count(True) == 5
    assert outcomes.count(False) == 7


def test_create_rate_limit_backend_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RATE_LIMIT_BACKEND", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)
    assert isinstance(create_rate_limit_backend(), InMemoryRateLimitBackend)

    monkeypatch.setenv("RATE_LIMIT_BACKEND", "redis")
    with pytest.raises(RuntimeError, match="REDIS_URL"):
        create_rate_limit_backend()

    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    orig_import = __import__

    def fake_import(name: str, *args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        if name == "redis":
            raise ImportError("no redis")
        return orig_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", fake_import)
    assert isinstance(create_rate_limit_backend(), InMemoryRateLimitBackend)


def test_remote_relay_hub_and_pubsub_hook() -> None:
    class _FakeWS:
        def __init__(self) -> None:
            self.sent: list[dict] = []
            self.closed: list[tuple[int, str]] = []

        async def send_json(self, msg: dict) -> None:
            self.sent.append(msg)

        async def close(self, code: int = 1000, reason: str = "") -> None:
            self.closed.append((code, reason))

    forwarded: list[tuple[str, str, dict]] = []

    async def hook(channel: str, device_id: str, message: dict) -> None:
        forwarded.append((channel, device_id, message))

    async def scenario() -> None:
        hub = RemoteRelayHub(pubsub_hook=hook)
        dev_ws = _FakeWS()
        con_ws = _FakeWS()

        assert await hub.attach_console("d1", con_ws) is False
        await hub.attach_device("d1", dev_ws)
        assert await hub.is_online("d1") is True

        await hub.update_device_info("d1", {
            "lanBaseUrl": "http://192.168.1.2:8080",
            "lanAuthToken": "tok",
            "lanConsoleUrl": "https://blocked.invalid",
        })
        info = await hub.device_info("d1")
        assert info["lanBaseUrl"] == "http://192.168.1.2:8080"
        assert info["lanConsoleUrl"] == ""

        assert await hub.send_to_device("d1", {"type": "ping"}) is True
        assert dev_ws.sent[-1] == {"type": "ping"}
        assert await hub.send_to_device("d_missing", {"type": "ping"}) is False
        assert forwarded[-1] == ("device", "d_missing", {"type": "ping"})

        await hub.send_to_consoles("d1", {"type": "evt"})
        assert con_ws.sent[-1] == {"type": "evt"}
        assert forwarded[-1] == ("consoles", "d1", {"type": "evt"})

        fut = await hub.open_http_request("r1")
        assert await hub.resolve_http_response("r1", {"status": 200}) is True
        assert await fut == {"status": 200}
        await hub.cancel_http_request("r2")

        await hub.close_device("d1", code=4003, reason="done")
        assert dev_ws.closed == [(4003, "done")]
        assert con_ws.closed == [(4003, "done")]
        assert await hub.is_online("d1") is False

    asyncio.run(scenario())


def test_asgi_lifespan_without_on_event_hooks(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    server_dir = Path(__file__).resolve().parent
    for py in sorted(server_dir.glob("*.py")):
        if py.name == Path(__file__).name:
            continue
        text = py.read_text(encoding="utf-8")
        assert "on_event(" not in text, f"{py.name} still uses on_event()"
        assert "add_event_handler(" not in text, f"{py.name} still uses add_event_handler()"

    assert app_module.app.router.lifespan_context is not None
    env = os.environ.copy()
    env.update({
        "OCTO_DB": str(tmp_path / "lifespan.db"),
        "JWT_SECRET": "lifespan-test-only",
        "PAYMENT_PROVIDER": "mock",
        "ENABLE_COST_SNAPSHOTS": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    code = (
        "import app; from fastapi.testclient import TestClient\n"
        "assert app.app.router.lifespan_context is not None\n"
        "with TestClient(app.app) as client:\n"
        "    r = client.get('/healthz')\n"
        "    assert r.status_code == 200 and r.json()['db'] == 'ok'\n"
    )
    proc = subprocess.run(
        [sys.executable, "-B", "-c", code],
        cwd=server_dir,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
