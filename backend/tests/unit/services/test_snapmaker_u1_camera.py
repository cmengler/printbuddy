"""Snapmaker U1 camera keepalive: activation, health recovery, and print-state reconcile."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from email.utils import formatdate

import httpx
import pytest

from backend.app.services.snapmaker_u1_camera import (
    ActivationError,
    CameraController,
    CameraHealth,
    ControllerState,
    DesiredState,
    HealthSnapshot,
    SnapmakerU1CameraService,
    activate_camera,
    camera_endpoints,
    check_camera_health,
)

TOKEN = "super-secret-token"
MONITOR_URL = "http://10.0.0.5/server/files/camera/monitor.jpg"


class FakeState:
    def __init__(self, state: str, *, connected: bool = True) -> None:
        self.state = state
        self.connected = connected


class FakeClient:
    def __init__(
        self,
        state: FakeState,
        *,
        token: str | None = TOKEN,
        base_url: str | None = "http://10.0.0.5:7125/",
        live_u1: bool = False,
        camera_token: str | None = None,
        camera_base_url: str | None = None,
    ) -> None:
        self.state = state
        self.auth_token = token
        self.base_url = base_url
        self.live_u1 = live_u1
        self.camera_token = camera_token
        self.camera_base_url = camera_base_url

    def _is_snapmaker_u1(self) -> bool:
        return self.live_u1


class FakeManager:
    def __init__(self) -> None:
        self._models: dict[int, str | None] = {}
        self._clients: dict[int, FakeClient] = {}

    def get_all_statuses(self) -> dict[int, FakeState]:
        return {printer_id: client.state for printer_id, client in self._clients.items()}

    def get_client(self, printer_id: int) -> FakeClient | None:
        return self._clients.get(printer_id)


class FakeSocket:
    def __init__(self, messages: list[str], *, delay: float = 0) -> None:
        self.messages = list(messages)
        self.sent: list[str] = []
        self.delay = delay
        self.closed = False

    async def send(self, data: str) -> None:
        self.sent.append(data)

    async def recv(self) -> str:
        if self.delay:
            await asyncio.sleep(self.delay)
        if not self.messages:
            await asyncio.sleep(30)
            raise AssertionError("websocket recv was not given a message")
        return self.messages.pop(0)

    async def close(self) -> None:
        self.closed = True


class FakeConnect:
    def __init__(self, socket: FakeSocket) -> None:
        self.socket = socket

    async def __aenter__(self) -> FakeSocket:
        return self.socket

    async def __aexit__(self, *_args: object) -> bool:
        self.socket.closed = True
        return False


@pytest.fixture
async def http_client():
    client = httpx.AsyncClient()
    try:
        yield client
    finally:
        await client.aclose()


def _headers(age_seconds: float) -> dict[str, str]:
    now = time.time()
    return {
        "Date": formatdate(now, usegmt=True),
        "Last-Modified": formatdate(now - age_seconds, usegmt=True),
    }


async def _healthy(*_args: object, **_kwargs: object) -> HealthSnapshot:
    return HealthSnapshot(health=CameraHealth.healthy, checked_at=datetime.now(timezone.utc))


def _controller(
    http_client: httpx.AsyncClient,
    activate,
    health=_healthy,
    **kwargs: object,
) -> CameraController:
    return CameraController(
        4,
        "ws://10.0.0.5/websocket?token=super-secret-token",
        MONITOR_URL,
        http_client,
        activate_fn=activate,
        health_fn=health,
        **kwargs,
    )


async def _activate(**overrides: object) -> None:
    values: dict[str, object] = {
        "printer_id": 4,
        "url": f"ws://10.0.0.5/websocket?token={TOKEN}",
        "interval": 0,
        "connect_timeout": 1,
        "response_timeout": 1,
        "register_socket": lambda _socket: None,
        "clear_socket": lambda: None,
    }
    values.update(overrides)
    await activate_camera(**values)  # type: ignore[arg-type]


def test_camera_endpoints_follow_the_moonraker_base_url() -> None:
    websocket_url, camera_url = camera_endpoints("http://10.0.0.5:7125/", "a b") or ("", "")
    assert websocket_url == "ws://10.0.0.5:7125/websocket?token=a%20b"
    assert camera_url == "http://10.0.0.5:7125/server/files/camera/monitor.jpg"

    secure_socket, secure_camera = camera_endpoints("https://u1.local/server/", TOKEN) or ("", "")
    assert secure_socket == f"wss://u1.local/websocket?token={TOKEN}"
    assert secure_camera == "https://u1.local/server/files/camera/monitor.jpg"
    assert camera_endpoints("not a url", TOKEN) is None


async def test_check_camera_health_classifies_age_and_missing_dates() -> None:
    def fresh(request: httpx.Request) -> httpx.Response:
        assert request.method == "HEAD"
        return httpx.Response(200, headers=_headers(2))

    def stale(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers=_headers(30))

    def at_threshold(_request: httpx.Request) -> httpx.Response:
        base = 1_700_000_000.0
        return httpx.Response(
            200,
            headers={
                "Date": formatdate(base, usegmt=True),
                "Last-Modified": formatdate(base - 15, usegmt=True),
            },
        )

    def missing_date(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Last-Modified": formatdate(time.time(), usegmt=True)})

    async with httpx.AsyncClient(transport=httpx.MockTransport(fresh)) as client:
        snapshot = await check_camera_health(client, MONITOR_URL, stale_threshold=15, timeout=1)
    assert snapshot.health is CameraHealth.healthy
    assert snapshot.image_age_seconds is not None
    assert snapshot.image_age_seconds < 15

    async with httpx.AsyncClient(transport=httpx.MockTransport(stale)) as client:
        snapshot = await check_camera_health(client, MONITOR_URL, stale_threshold=15, timeout=1)
    assert snapshot.health is CameraHealth.stale

    async with httpx.AsyncClient(transport=httpx.MockTransport(at_threshold)) as client:
        snapshot = await check_camera_health(client, MONITOR_URL, stale_threshold=15, timeout=1)
    assert snapshot.image_age_seconds == 15
    assert snapshot.health is CameraHealth.healthy

    async with httpx.AsyncClient(transport=httpx.MockTransport(missing_date)) as client:
        snapshot = await check_camera_health(client, MONITOR_URL, stale_threshold=15, timeout=1)
    assert snapshot.health is CameraHealth.unknown


async def test_activation_ack_sends_start_monitor_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    socket = FakeSocket([json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}})])
    seen: dict[str, object] = {}
    registered: list[FakeSocket] = []
    cleared: list[bool] = []

    def connect(url: str, **kwargs: object) -> FakeConnect:
        seen["url"] = url
        seen["proxy"] = kwargs.get("proxy")
        return FakeConnect(socket)

    monkeypatch.setattr("backend.app.services.snapmaker_u1_camera.connect", connect)
    await _activate(register_socket=registered.append, clear_socket=lambda: cleared.append(True))

    body = json.loads(socket.sent[0])
    assert body["method"] == "camera.start_monitor"
    assert body["id"] == 1
    assert body["params"] == {"req_id": 1, "domain": "lan", "interval": 0}
    assert str(seen["url"]).endswith(f"token={TOKEN}")
    assert seen["proxy"] is None
    assert TOKEN not in json.dumps(body)
    assert registered == [socket]
    assert cleared == [True]
    assert socket.closed is True


async def test_activation_accepts_matching_id_after_unrelated_message(monkeypatch: pytest.MonkeyPatch) -> None:
    socket = FakeSocket(
        [
            json.dumps({"jsonrpc": "2.0", "id": 99, "result": {}}),
            json.dumps({"jsonrpc": "2.0", "id": "1", "result": {"ok": True}}),
        ]
    )
    monkeypatch.setattr(
        "backend.app.services.snapmaker_u1_camera.connect",
        lambda *_args, **_kwargs: FakeConnect(socket),
    )
    await _activate()


async def test_activation_error_and_malformed_response_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    busy = FakeSocket([json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"code": 1, "message": "camera busy"}})])
    monkeypatch.setattr(
        "backend.app.services.snapmaker_u1_camera.connect",
        lambda *_args, **_kwargs: FakeConnect(busy),
    )
    with pytest.raises(ActivationError, match="camera busy"):
        await _activate()

    malformed = FakeSocket(["not-json"])
    monkeypatch.setattr(
        "backend.app.services.snapmaker_u1_camera.connect",
        lambda *_args, **_kwargs: FakeConnect(malformed),
    )
    with pytest.raises(ActivationError, match="malformed"):
        await _activate()


async def test_activation_timeout_and_connection_error_redact_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    hanging = FakeSocket([], delay=5)
    monkeypatch.setattr(
        "backend.app.services.snapmaker_u1_camera.connect",
        lambda *_args, **_kwargs: FakeConnect(hanging),
    )
    with pytest.raises(ActivationError, match="response timed out"):
        await _activate(response_timeout=0.05)

    def connect(url: str, **_kwargs: object) -> FakeConnect:
        raise OSError(f"connect failed for {url}")

    monkeypatch.setattr("backend.app.services.snapmaker_u1_camera.connect", connect)
    with pytest.raises(ActivationError) as raised:
        await _activate()
    assert TOKEN not in str(raised.value)
    assert "token=***" in str(raised.value)


async def test_ack_marks_the_controller_active(http_client: httpx.AsyncClient) -> None:
    ready = asyncio.Event()

    async def activate(**_kwargs: object) -> None:
        ready.set()

    controller = _controller(http_client, activate, keepalive_interval=30, health_check_interval=30)
    try:
        await controller.start()
        await asyncio.wait_for(ready.wait(), timeout=1)
        status = controller.status()
        assert status.desired_state is DesiredState.enabled
        assert status.controller_state is ControllerState.active
        assert status.keepalive_running is True
        assert status.last_activation_error is None
        assert status.last_successful_activation is not None
        assert TOKEN not in status.host
    finally:
        await controller.stop()


async def test_rejected_activation_is_recorded_and_keepalive_continues(
    http_client: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = {"count": 0}

    async def activate(**kwargs: object) -> None:
        calls["count"] += 1
        raise ActivationError(f"camera busy {kwargs['url']}")

    controller = _controller(http_client, activate, keepalive_interval=0.02, health_check_interval=30)
    try:
        with caplog.at_level(logging.WARNING):
            await controller.start()
            deadline = asyncio.get_running_loop().time() + 1
            while calls["count"] < 2 and asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.01)
        assert calls["count"] >= 2
        status = controller.status()
        assert status.controller_state is ControllerState.error
        assert status.keepalive_running is True
        assert status.last_activation_error is not None
        assert "camera busy" in status.last_activation_error
        assert TOKEN not in status.last_activation_error
        assert "token=***" in status.last_activation_error
        assert TOKEN not in caplog.text
    finally:
        await controller.stop()


async def test_stale_image_reactivates_after_cooldown(http_client: httpx.AsyncClient) -> None:
    calls = {"count": 0}

    async def activate(**_kwargs: object) -> None:
        calls["count"] += 1

    async def health(*_args: object, **_kwargs: object) -> HealthSnapshot:
        return HealthSnapshot(health=CameraHealth.stale, image_age_seconds=40, checked_at=datetime.now(timezone.utc))

    controller = _controller(
        http_client,
        activate,
        health,
        keepalive_interval=30,
        health_check_interval=0.02,
        activation_cooldown=0,
    )
    try:
        await controller.start()
        deadline = asyncio.get_running_loop().time() + 1
        while calls["count"] < 2 and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.01)
        assert calls["count"] >= 2
        assert controller.status().camera_health is CameraHealth.stale
    finally:
        await controller.stop()


async def test_unknown_health_does_not_reactivate(http_client: httpx.AsyncClient) -> None:
    calls = {"count": 0}
    started = asyncio.Event()

    async def activate(**_kwargs: object) -> None:
        calls["count"] += 1
        started.set()

    async def health(*_args: object, **_kwargs: object) -> HealthSnapshot:
        return HealthSnapshot(health=CameraHealth.unknown, checked_at=datetime.now(timezone.utc))

    controller = _controller(
        http_client,
        activate,
        health,
        keepalive_interval=30,
        health_check_interval=0.02,
        activation_cooldown=0,
    )
    try:
        await controller.start()
        await asyncio.wait_for(started.wait(), timeout=1)
        await asyncio.sleep(0.1)
        assert calls["count"] == 1
        assert controller.status().camera_health is CameraHealth.unknown
    finally:
        await controller.stop()


def _service(
    manager: FakeManager,
    http_client: httpx.AsyncClient,
    activate,
    health=_healthy,
) -> SnapmakerU1CameraService:
    return SnapmakerU1CameraService(
        printer_manager=manager,
        activate_fn=activate,
        health_fn=health,
        http_client=http_client,
    )


async def _wait_until(predicate, timeout: float = 1) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition was not met")


@pytest.mark.parametrize("state", ["RUNNING", "PAUSE"])
async def test_reconcile_starts_a_job_already_active(http_client: httpx.AsyncClient, state: str) -> None:
    manager = FakeManager()
    manager._models[4] = "Snapmaker U1"
    manager._clients[4] = FakeClient(FakeState(state))
    urls: list[str] = []
    started = asyncio.Event()

    async def activate(**kwargs: object) -> None:
        urls.append(str(kwargs["url"]))
        started.set()

    service = _service(manager, http_client, activate)
    try:
        await service.reconcile()
        await asyncio.wait_for(started.wait(), timeout=1)
        assert urls == [f"ws://10.0.0.5:7125/websocket?token={TOKEN}"]
        assert service._controllers[4].status().desired_state is DesiredState.enabled
        await service.reconcile()
        assert urls == [f"ws://10.0.0.5:7125/websocket?token={TOKEN}"]
    finally:
        await service.stop()


@pytest.mark.parametrize("ended", ["IDLE", "FINISH"])
async def test_reconcile_stops_when_the_job_ends(http_client: httpx.AsyncClient, ended: str) -> None:
    manager = FakeManager()
    manager._models[4] = "Snapmaker U1"
    client = FakeClient(FakeState("RUNNING"))
    manager._clients[4] = client
    started = asyncio.Event()

    async def activate(**_kwargs: object) -> None:
        started.set()
        await asyncio.Event().wait()

    service = _service(manager, http_client, activate)
    try:
        await service.reconcile()
        await asyncio.wait_for(started.wait(), timeout=1)
        client.state.state = ended
        await service.reconcile()
        assert service._controllers == {}
    finally:
        await service.stop()


async def test_reconcile_ignores_other_printers_and_a_u1_without_a_token(
    http_client: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    manager = FakeManager()
    manager._models[1] = "X1 Carbon"
    manager._clients[1] = FakeClient(FakeState("RUNNING"), token="other-token")
    manager._models[2] = "Snapmaker U1"
    manager._clients[2] = FakeClient(FakeState("RUNNING"), token=None)
    manager._models[3] = "Snapmaker U1"
    manager._clients[3] = FakeClient(FakeState("RUNNING"), token="   ")
    manager._models[5] = "Snapmaker U1"
    manager._clients[5] = FakeClient(FakeState("RUNNING", connected=False))

    async def activate(**_kwargs: object) -> None:
        raise AssertionError("camera activation was not expected")

    service = _service(manager, http_client, activate)
    try:
        with caplog.at_level(logging.WARNING):
            await service.reconcile()
            await service.reconcile()
        assert service._controllers == {}
        assert caplog.text.count("no camera token") == 2
        assert "other-token" not in caplog.text
    finally:
        await service.stop()


async def test_reconcile_uses_live_u1_detection_and_updates_the_address(
    http_client: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    manager = FakeManager()
    manager._models[8] = None
    client = FakeClient(FakeState("RUNNING"), base_url="http://10.1.1.8/", live_u1=True)
    manager._clients[8] = client
    started = asyncio.Event()

    async def activate(**_kwargs: object) -> None:
        started.set()

    service = _service(manager, http_client, activate)
    try:
        with caplog.at_level(logging.DEBUG):
            await service.reconcile()
            await asyncio.wait_for(started.wait(), timeout=1)
            client.base_url = "https://u1.local:443/"
            await service.reconcile()
        controller = service._controllers[8]
        assert controller.websocket_url == f"wss://u1.local:443/websocket?token={TOKEN}"
        assert controller.camera_http_url == "https://u1.local:443/server/files/camera/monitor.jpg"
        assert TOKEN not in caplog.text
    finally:
        await service.stop()


async def test_service_start_keeps_an_already_running_job_awake_until_shutdown(
    http_client: httpx.AsyncClient,
) -> None:
    manager = FakeManager()
    manager._models[4] = "Snapmaker U1"
    manager._clients[4] = FakeClient(FakeState("RUNNING"))
    ready = asyncio.Event()

    async def activate(**_kwargs: object) -> None:
        ready.set()
        await asyncio.Event().wait()

    service = SnapmakerU1CameraService(
        printer_manager=manager,
        activate_fn=activate,
        health_fn=_healthy,
        reconcile_interval=0.02,
        http_client=http_client,
    )
    await service.start()
    try:
        await asyncio.wait_for(ready.wait(), timeout=1)
        assert service._controllers[4].keepalive_active()
    finally:
        await service.stop()
    assert service._controllers == {}


async def _hold_until_released(**_kwargs: object) -> None:
    await asyncio.Event().wait()


async def test_camera_token_uses_the_printer_web_port(http_client: httpx.AsyncClient) -> None:
    manager = FakeManager()
    manager._models[4] = "Snapmaker U1"
    manager._clients[4] = FakeClient(
        FakeState("IDLE"),
        token="moonraker-key",
        camera_token="camera-key",
        camera_base_url="http://192.168.1.200",
    )
    urls: list[str] = []
    started = asyncio.Event()

    async def activate(**kwargs: object) -> None:
        urls.append(str(kwargs["url"]))
        started.set()
        await _hold_until_released()

    service = _service(manager, http_client, activate)
    try:
        assert await service.acquire_viewer(4) is True
        await asyncio.wait_for(started.wait(), timeout=1)
        assert urls == ["ws://192.168.1.200/websocket?token=camera-key"]
    finally:
        await service.stop()


async def test_viewer_hold_starts_an_idle_u1_and_stops_on_release(http_client: httpx.AsyncClient) -> None:
    manager = FakeManager()
    manager._models[4] = "Snapmaker U1"
    manager._clients[4] = FakeClient(FakeState("IDLE"))
    started = asyncio.Event()

    async def activate(**_kwargs: object) -> None:
        started.set()
        await _hold_until_released()

    service = _service(manager, http_client, activate)
    try:
        assert await service.acquire_viewer(4) is True
        await asyncio.wait_for(started.wait(), timeout=1)
        assert service._controllers[4].keepalive_active()
        await service.release_viewer(4)
        assert service._controllers == {}
        assert service._viewer_holds == {}
    finally:
        await service.stop()


async def test_releasing_a_viewer_during_a_print_leaves_the_keepalive_running(
    http_client: httpx.AsyncClient,
) -> None:
    manager = FakeManager()
    manager._models[4] = "Snapmaker U1"
    manager._clients[4] = FakeClient(FakeState("RUNNING"))
    started = asyncio.Event()

    async def activate(**_kwargs: object) -> None:
        started.set()
        await _hold_until_released()

    service = _service(manager, http_client, activate)
    try:
        await service.reconcile()
        await asyncio.wait_for(started.wait(), timeout=1)
        assert await service.acquire_viewer(4) is False
        await service.release_viewer(4)
        assert service._controllers[4].keepalive_active()
    finally:
        await service.stop()


async def test_two_viewer_holds_require_two_releases(http_client: httpx.AsyncClient) -> None:
    manager = FakeManager()
    manager._models[4] = "Snapmaker U1"
    manager._clients[4] = FakeClient(FakeState("IDLE"))

    async def activate(**_kwargs: object) -> None:
        await _hold_until_released()

    service = _service(manager, http_client, activate)
    try:
        assert await service.acquire_viewer(4) is True
        assert await service.acquire_viewer(4) is False
        await service.release_viewer(4)
        assert service._controllers[4].keepalive_active()
        await service.release_viewer(4)
        assert service._controllers == {}
    finally:
        await service.stop()


async def test_viewer_hold_ignores_a_printer_that_is_not_a_u1(http_client: httpx.AsyncClient) -> None:
    manager = FakeManager()
    manager._models[1] = "X1 Carbon"
    manager._clients[1] = FakeClient(FakeState("IDLE"))

    async def activate(**_kwargs: object) -> None:
        raise AssertionError("camera activation was not expected")

    service = _service(manager, http_client, activate)
    try:
        assert await service.acquire_viewer(1) is False
        assert service._controllers == {}
        assert service._viewer_holds == {}
        await service.release_viewer(1)
        assert service._controllers == {}
    finally:
        await service.stop()
