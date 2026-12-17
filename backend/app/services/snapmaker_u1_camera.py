"""Keep a Snapmaker U1 camera publishing frames for the whole print job.

The printer's camera goes idle unless something repeats ``camera.start_monitor``
on its websocket. While a U1 job is printing or paused, this service sends that
request, repeats it, and HEADs ``monitor.jpg`` so a stale image is activated
again. There is no camera-off command: stopping the keepalive lets the printer
idle on its own.

The camera socket is the printer's own web port (``camera_base_url``), not
Moonraker's ``:7125`` API. The websocket token is ``camera_token`` when that
printer has one, otherwise ``auth_token``. Neither is written to logs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from enum import Enum
from typing import Any, TypeGuard
from urllib.parse import quote, urlparse

import httpx
from websockets.asyncio.client import connect

logger = logging.getLogger(__name__)

# Same timings as the standalone Snapmaker camera daemon.
CAMERA_INTERVAL = 0
KEEPALIVE_INTERVAL = 10.0
HEALTH_CHECK_INTERVAL = 5.0
STALE_THRESHOLD = 15.0
ACTIVATION_COOLDOWN = 10.0
WEBSOCKET_CONNECT_TIMEOUT = 5.0
WEBSOCKET_RESPONSE_TIMEOUT = 5.0
HTTP_TIMEOUT = 5.0
MAX_BACKOFF_SECONDS = 60.0
RECONCILE_INTERVAL = 2.0

_ACTIVE_PRINT_STATES = frozenset({"RUNNING", "PAUSE"})
_RPC_ID = 1
_TOKEN_RE = re.compile(r"(token=)[^&\s\"']+", re.IGNORECASE)

ActivateFn = Callable[..., Awaitable[None]]
HealthFn = Callable[..., Awaitable["HealthSnapshot"]]


class DesiredState(str, Enum):
    enabled = "enabled"
    disabled = "disabled"


class ControllerState(str, Enum):
    starting = "starting"
    active = "active"
    stopping = "stopping"
    stopped = "stopped"
    error = "error"


class CameraHealth(str, Enum):
    healthy = "healthy"
    stale = "stale"
    unavailable = "unavailable"
    unknown = "unknown"


class ActivationError(Exception):
    """The printer did not acknowledge camera.start_monitor."""


def redact(value: str) -> str:
    """Remove websocket tokens from a string before it is logged or stored."""
    return _TOKEN_RE.sub(r"\1***", value)


@dataclass(slots=True)
class HealthSnapshot:
    health: CameraHealth
    image_timestamp: datetime | None = None
    image_age_seconds: float | None = None
    checked_at: datetime | None = None
    error: str | None = None


@dataclass(slots=True)
class CameraStatus:
    printer_id: int
    host: str
    desired_state: DesiredState
    controller_state: ControllerState
    keepalive_running: bool
    last_successful_activation: datetime | None = None
    last_activation_attempt: datetime | None = None
    last_activation_error: str | None = None
    last_camera_image_timestamp: datetime | None = None
    last_successful_camera_health_check: datetime | None = None
    camera_image_age_seconds: float | None = None
    camera_health: CameraHealth = CameraHealth.unknown


def _nonempty(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _camera_token(client: object) -> str | None:
    """U1 camera token, falling back to the Moonraker API token."""
    return _nonempty(getattr(client, "camera_token", None)) or _nonempty(getattr(client, "auth_token", None))


def _camera_base_url(client: object) -> str | None:
    """Printer web origin when the client has one, otherwise the Moonraker URL."""
    return _nonempty(getattr(client, "camera_base_url", None)) or _nonempty(getattr(client, "base_url", None))


def camera_endpoints(base_url: str, token: str) -> tuple[str, str] | None:
    """Return ``(websocket_url, monitor_jpg_url)`` for a Moonraker base URL.

    The path on ``base_url`` is ignored. A URL with no host returns None.
    """
    parsed = urlparse(base_url.strip())
    host = parsed.hostname
    if not host:
        return None
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    scheme = "https" if parsed.scheme == "https" else "http"
    netloc = host if parsed.port is None else f"{host}:{parsed.port}"
    websocket_url = f"{'wss' if scheme == 'https' else 'ws'}://{netloc}/websocket?token={quote(token, safe='')}"
    camera_url = f"{scheme}://{netloc}/server/files/camera/monitor.jpg"
    return websocket_url, camera_url


def _parse_http_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _redacted_error(exc: BaseException, *, limit: int = 500) -> str:
    detail = redact(str(exc)).strip() or exc.__class__.__name__
    return detail[:limit]


async def check_camera_health(
    client: httpx.AsyncClient,
    url: str,
    *,
    stale_threshold: float,
    timeout: float,
) -> HealthSnapshot:
    """HEAD ``monitor.jpg`` and classify it from Date and Last-Modified."""
    try:
        response = await client.head(url, timeout=timeout, follow_redirects=True)
    except (httpx.HTTPError, OSError) as exc:
        return HealthSnapshot(health=CameraHealth.unavailable, error=_redacted_error(exc, limit=300))

    if response.status_code < 200 or response.status_code >= 300:
        return HealthSnapshot(health=CameraHealth.unavailable, error=f"http {response.status_code}")

    checked_at = datetime.now(timezone.utc)
    image_timestamp = _parse_http_date(response.headers.get("last-modified"))
    server_date = _parse_http_date(response.headers.get("date"))
    if image_timestamp is None or server_date is None:
        return HealthSnapshot(
            health=CameraHealth.unknown,
            image_timestamp=image_timestamp,
            checked_at=checked_at,
        )

    age = round((server_date - image_timestamp).total_seconds(), 3)
    health = CameraHealth.stale if age > stale_threshold else CameraHealth.healthy
    return HealthSnapshot(
        health=health,
        image_timestamp=image_timestamp,
        image_age_seconds=age,
        checked_at=checked_at,
    )


async def activate_camera(
    *,
    printer_id: int,
    url: str,
    interval: int,
    connect_timeout: float,
    response_timeout: float,
    register_socket: Callable[[Any], None],
    clear_socket: Callable[[], None],
) -> None:
    """Send one ``camera.start_monitor`` and wait for its JSON-RPC ack."""
    logger.info("Sending camera.start_monitor for printer %s (interval %s)", printer_id, interval)
    try:
        # The printer is on the LAN. Do not follow HTTP_PROXY for this socket.
        async with connect(url, open_timeout=connect_timeout, close_timeout=2, proxy=None) as websocket:
            register_socket(websocket)
            try:
                payload = {
                    "jsonrpc": "2.0",
                    "id": _RPC_ID,
                    "method": "camera.start_monitor",
                    "params": {
                        "req_id": _RPC_ID,
                        "domain": "lan",
                        "interval": interval,
                    },
                }
                await websocket.send(json.dumps(payload))
                await _wait_for_ack(websocket, response_timeout)
            finally:
                clear_socket()
    except asyncio.CancelledError:
        raise
    except ActivationError:
        raise
    except TimeoutError:
        raise ActivationError("websocket connection timed out") from None
    except Exception as exc:
        raise ActivationError(_redacted_error(exc, limit=300)) from None
    logger.info("Camera activation acknowledged for printer %s", printer_id)


async def _wait_for_ack(websocket: Any, response_timeout: float) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + response_timeout
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise ActivationError("websocket response timed out")
        try:
            raw = await asyncio.wait_for(websocket.recv(), timeout=remaining)
        except TimeoutError:
            raise ActivationError("websocket response timed out") from None
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise ActivationError(_redacted_error(exc, limit=300) or "websocket closed before response") from None
        message = _decode_message(raw)
        if message.get("id") != _RPC_ID and message.get("id") != str(_RPC_ID):
            continue
        if message.get("error"):
            raise ActivationError(_rpc_error_text(message["error"]))
        return


def _decode_message(raw: Any) -> dict[str, Any]:
    if isinstance(raw, bytes):
        try:
            raw = raw.decode()
        except UnicodeError as exc:
            raise ActivationError("malformed JSON-RPC response") from exc
    if not isinstance(raw, str):
        raise ActivationError("malformed JSON-RPC response")
    try:
        message = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ActivationError("malformed JSON-RPC response") from exc
    if not isinstance(message, dict):
        raise ActivationError("malformed JSON-RPC response")
    return message


def _rpc_error_text(error: Any) -> str:
    if isinstance(error, dict):
        message = error.get("message", "camera activation rejected")
    else:
        message = str(error)
    text = redact(str(message)).strip() or "camera activation rejected"
    return text[:300]


def _task_alive(task: asyncio.Task[Any] | None) -> TypeGuard[asyncio.Task[Any]]:
    return task is not None and not task.done()


def _is_snapmaker_u1_target(model: object, client: object) -> bool:
    if isinstance(model, str) and model.strip().lower() == "snapmaker u1":
        return True
    checker = getattr(client, "_is_snapmaker_u1", None)
    if not callable(checker):
        return False
    try:
        return bool(checker())
    except Exception:
        logger.debug("Snapmaker U1 camera target check failed")
        return False


class CameraController:
    """Keepalive and health recovery for one printer."""

    def __init__(
        self,
        printer_id: int,
        websocket_url: str,
        camera_http_url: str,
        http_client: httpx.AsyncClient,
        *,
        activate_fn: ActivateFn | None = None,
        health_fn: HealthFn | None = None,
        keepalive_interval: float = KEEPALIVE_INTERVAL,
        health_check_interval: float = HEALTH_CHECK_INTERVAL,
        stale_threshold: float = STALE_THRESHOLD,
        activation_cooldown: float = ACTIVATION_COOLDOWN,
        camera_interval: int = CAMERA_INTERVAL,
        connect_timeout: float = WEBSOCKET_CONNECT_TIMEOUT,
        response_timeout: float = WEBSOCKET_RESPONSE_TIMEOUT,
        http_timeout: float = HTTP_TIMEOUT,
    ) -> None:
        self.printer_id = printer_id
        self.websocket_url = websocket_url
        self.camera_http_url = camera_http_url
        self._http_client = http_client
        self._activate_fn = activate_fn or activate_camera
        self._health_fn = health_fn or check_camera_health
        self.keepalive_interval = keepalive_interval
        self.health_check_interval = health_check_interval
        self.stale_threshold = stale_threshold
        self.activation_cooldown = activation_cooldown
        self.camera_interval = camera_interval
        self._connect_timeout = connect_timeout
        self._response_timeout = response_timeout
        self._http_timeout = http_timeout
        self._desired = DesiredState.disabled
        self._state = ControllerState.stopped
        self._keepalive_task: asyncio.Task[None] | None = None
        self._health_task: asyncio.Task[None] | None = None
        self._background: set[asyncio.Task[None]] = set()
        self._lifecycle = asyncio.Lock()
        self._activation_lock = asyncio.Lock()
        self._socket: Any = None
        self._last_attempt_monotonic: float | None = None
        self._consecutive_failures = 0
        self.last_successful_activation: datetime | None = None
        self.last_activation_attempt: datetime | None = None
        self.last_activation_error: str | None = None
        self.last_camera_image_timestamp: datetime | None = None
        self.last_successful_camera_health_check: datetime | None = None
        self.camera_image_age_seconds: float | None = None
        self.camera_health = CameraHealth.unknown

    async def start(self) -> CameraStatus:
        async with self._lifecycle:
            already_running = _task_alive(self._keepalive_task)
            self._desired = DesiredState.enabled
            if self._state is not ControllerState.active:
                self._state = ControllerState.starting
            self._ensure_tasks()
            if already_running:
                self._spawn(self._activate(respect_cooldown=False))
            logger.info("Snapmaker U1 camera keepalive started for printer %s", self.printer_id)
            return self.status()

    async def stop(self) -> CameraStatus:
        async with self._lifecycle:
            self._desired = DesiredState.disabled
            self._state = ControllerState.stopping
            await self._close_socket()
            tasks = self._running_tasks()
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self._keepalive_task = None
            self._health_task = None
            self._background.clear()
            self._state = ControllerState.stopped
            logger.info("Snapmaker U1 camera keepalive stopped for printer %s", self.printer_id)
            return self.status()

    def keepalive_active(self) -> bool:
        return self._desired is DesiredState.enabled and _task_alive(self._keepalive_task)

    def status(self) -> CameraStatus:
        return CameraStatus(
            printer_id=self.printer_id,
            host=urlparse(self.camera_http_url).netloc,
            desired_state=self._desired,
            controller_state=self._state,
            keepalive_running=_task_alive(self._keepalive_task),
            last_successful_activation=self.last_successful_activation,
            last_activation_attempt=self.last_activation_attempt,
            last_activation_error=self.last_activation_error,
            last_camera_image_timestamp=self.last_camera_image_timestamp,
            last_successful_camera_health_check=self.last_successful_camera_health_check,
            camera_image_age_seconds=self.camera_image_age_seconds,
            camera_health=self.camera_health,
        )

    def _ensure_tasks(self) -> None:
        if not _task_alive(self._keepalive_task):
            self._keepalive_task = asyncio.create_task(
                self._keepalive_loop(),
                name=f"snapmaker-camera-keepalive-{self.printer_id}",
            )
        if not _task_alive(self._health_task):
            self._health_task = asyncio.create_task(
                self._health_loop(),
                name=f"snapmaker-camera-health-{self.printer_id}",
            )

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(coro, name=f"snapmaker-camera-activate-{self.printer_id}")
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def _running_tasks(self) -> list[asyncio.Task[Any]]:
        tasks: list[asyncio.Task[Any]] = []
        for task in (self._keepalive_task, self._health_task, *tuple(self._background)):
            if _task_alive(task):
                tasks.append(task)
        return tasks

    async def _keepalive_loop(self) -> None:
        while self._desired is DesiredState.enabled:
            await self._activate(respect_cooldown=False)
            if self._desired is not DesiredState.enabled:
                break
            await asyncio.sleep(self._keepalive_wait())

    async def _health_loop(self) -> None:
        while self._desired is DesiredState.enabled:
            await asyncio.sleep(self.health_check_interval)
            if self._desired is not DesiredState.enabled:
                break
            snapshot = await self._read_health()
            self._apply_health(snapshot)
            if snapshot.health in {CameraHealth.stale, CameraHealth.unavailable}:
                await self._activate(respect_cooldown=True)

    async def _read_health(self) -> HealthSnapshot:
        try:
            return await self._health_fn(
                self._http_client,
                self.camera_http_url,
                stale_threshold=self.stale_threshold,
                timeout=self._http_timeout,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return HealthSnapshot(health=CameraHealth.unavailable, error=_redacted_error(exc, limit=300))

    def _apply_health(self, snapshot: HealthSnapshot) -> None:
        previous = self.camera_health
        self.camera_health = snapshot.health
        self.camera_image_age_seconds = snapshot.image_age_seconds
        if snapshot.image_timestamp is not None:
            self.last_camera_image_timestamp = snapshot.image_timestamp
        if snapshot.checked_at is not None and snapshot.health is not CameraHealth.unavailable:
            self.last_successful_camera_health_check = snapshot.checked_at
        if snapshot.health == previous:
            return
        if snapshot.error:
            logger.info(
                "Snapmaker U1 camera health for printer %s is %s: %s",
                self.printer_id,
                snapshot.health.value,
                redact(snapshot.error),
            )
        else:
            logger.info(
                "Snapmaker U1 camera health for printer %s is %s",
                self.printer_id,
                snapshot.health.value,
            )

    async def _activate(self, *, respect_cooldown: bool) -> None:
        async with self._activation_lock:
            if self._desired is not DesiredState.enabled:
                return
            now = time.monotonic()
            if (
                respect_cooldown
                and self._last_attempt_monotonic is not None
                and now - self._last_attempt_monotonic < self.activation_cooldown
            ):
                return
            self._last_attempt_monotonic = now
            self.last_activation_attempt = datetime.now(timezone.utc)
            try:
                await self._activate_fn(
                    printer_id=self.printer_id,
                    url=self.websocket_url,
                    interval=self.camera_interval,
                    connect_timeout=self._connect_timeout,
                    response_timeout=self._response_timeout,
                    register_socket=self._register_socket,
                    clear_socket=self._clear_socket,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._desired is not DesiredState.enabled:
                    return
                self._consecutive_failures += 1
                self.last_activation_error = _redacted_error(exc)
                self._state = ControllerState.error
                logger.warning(
                    "Snapmaker U1 camera activation failed for printer %s: %s",
                    self.printer_id,
                    self.last_activation_error,
                )
                return
            if self._desired is not DesiredState.enabled:
                return
            self._consecutive_failures = 0
            self.last_activation_error = None
            self.last_successful_activation = datetime.now(timezone.utc)
            was_active = self._state is ControllerState.active
            self._state = ControllerState.active
            if was_active:
                logger.debug("Snapmaker U1 camera activation succeeded for printer %s", self.printer_id)
            else:
                logger.info("Snapmaker U1 camera activation succeeded for printer %s", self.printer_id)

    def _keepalive_wait(self) -> float:
        if self._consecutive_failures <= 0:
            return self.keepalive_interval
        exponent = min(self._consecutive_failures, 6)
        return min(MAX_BACKOFF_SECONDS, self.keepalive_interval * (2**exponent))

    def _register_socket(self, websocket: Any) -> None:
        self._socket = websocket

    def _clear_socket(self) -> None:
        self._socket = None

    async def _close_socket(self) -> None:
        websocket = self._socket
        self._socket = None
        if websocket is None:
            return
        close = getattr(websocket, "close", None)
        if close is None:
            return
        try:
            result = close()
            if asyncio.iscoroutine(result):
                await result
        except Exception:
            logger.warning("Failed to close Snapmaker U1 camera websocket for printer %s", self.printer_id)


class SnapmakerU1CameraService:
    """Keep a U1 camera publishing frames while a job or a viewer needs it."""

    def __init__(
        self,
        *,
        printer_manager: Any = None,
        activate_fn: ActivateFn | None = None,
        health_fn: HealthFn | None = None,
        reconcile_interval: float = RECONCILE_INTERVAL,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._printer_manager = printer_manager
        self._activate_fn = activate_fn
        self._health_fn = health_fn
        self._reconcile_interval = reconcile_interval
        self._http = http_client
        self._owns_http = http_client is None
        self._task: asyncio.Task[None] | None = None
        self._controllers: dict[int, CameraController] = {}
        self._viewer_holds: dict[int, int] = {}
        self._warned_missing_token: set[int] = set()
        self._warned_missing_endpoint: set[int] = set()

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._http_client()
        logger.info("Starting Snapmaker U1 camera keepalive")
        self._task = asyncio.create_task(self._loop(), name="snapmaker-u1-camera")

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._viewer_holds.clear()
        await self._stop_all()
        client = self._http
        self._http = None
        if client is not None and self._owns_http:
            await client.aclose()
        logger.info("Stopped Snapmaker U1 camera keepalive")

    async def acquire_viewer(self, printer_id: int) -> bool:
        """Hold the camera for one viewer.

        Returns True only when this hold is what starts the keepalive, so the
        caller can wait for the first frames. A printer that is not a connected
        U1, or has no token, is left unchanged.
        """
        if not self._viewer_target(printer_id):
            return False
        was_running = self._controller_running(printer_id)
        self._viewer_holds[printer_id] = self._viewer_holds.get(printer_id, 0) + 1
        try:
            await self.reconcile()
        except BaseException:
            self._drop_viewer_hold(printer_id)
            raise
        return not was_running and self._controller_running(printer_id)

    async def release_viewer(self, printer_id: int) -> None:
        """Drop one viewer hold and stop the camera when nothing else needs it."""
        if printer_id not in self._viewer_holds:
            return
        self._drop_viewer_hold(printer_id)
        await self.reconcile()

    async def reconcile(self) -> None:
        """Match controllers to U1 printers that are printing, paused, or being watched."""
        manager = self._manager()
        statuses = manager.get_all_statuses()
        models = getattr(manager, "_models", {})
        active: dict[int, tuple[str, str]] = {}
        seen: set[int] = set()

        for printer_id, status in statuses.items():
            client = manager.get_client(printer_id)
            if client is None or not _is_snapmaker_u1_target(models.get(printer_id), client):
                continue
            seen.add(printer_id)
            connected = bool(getattr(status, "connected", False))
            printing = getattr(status, "state", None) in _ACTIVE_PRINT_STATES
            watching = self._viewer_holds.get(printer_id, 0) > 0
            if not connected or not (printing or watching):
                continue
            endpoints = self._endpoints_for(printer_id, client)
            if endpoints is None:
                continue
            self._warned_missing_token.discard(printer_id)
            self._warned_missing_endpoint.discard(printer_id)
            active[printer_id] = endpoints

        for printer_id in list(self._controllers):
            if printer_id not in active:
                await self._stop_controller(printer_id)
        for printer_id, (websocket_url, camera_url) in active.items():
            await self._ensure_started(printer_id, websocket_url, camera_url)

        # A printer that is no longer a U1 should be able to warn again if it returns.
        self._warned_missing_token.intersection_update(seen)
        self._warned_missing_endpoint.intersection_update(seen)

    async def _loop(self) -> None:
        while True:
            try:
                await self.reconcile()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("Snapmaker U1 camera reconcile failed: %s", exc.__class__.__name__)
            await asyncio.sleep(self._reconcile_interval)

    def _viewer_target(self, printer_id: int) -> bool:
        manager = self._manager()
        status = manager.get_all_statuses().get(printer_id)
        client = manager.get_client(printer_id)
        if status is None or client is None or not getattr(status, "connected", False):
            return False
        models = getattr(manager, "_models", {})
        if not _is_snapmaker_u1_target(models.get(printer_id), client):
            return False
        return self._endpoints_for(printer_id, client) is not None

    def _controller_running(self, printer_id: int) -> bool:
        controller = self._controllers.get(printer_id)
        return controller is not None and controller.keepalive_active()

    def _drop_viewer_hold(self, printer_id: int) -> None:
        count = self._viewer_holds.get(printer_id, 0) - 1
        if count > 0:
            self._viewer_holds[printer_id] = count
        else:
            self._viewer_holds.pop(printer_id, None)

    def _manager(self) -> Any:
        if self._printer_manager is not None:
            return self._printer_manager
        from backend.app.services.printer_manager import printer_manager

        return printer_manager

    def _http_client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=HTTP_TIMEOUT)
            self._owns_http = True
        return self._http

    def _endpoints_for(self, printer_id: int, client: object) -> tuple[str, str] | None:
        token = _camera_token(client)
        if token is None:
            self._warn_once(
                self._warned_missing_token,
                printer_id,
                "Snapmaker U1 printer %s has no camera token; camera keepalive skipped",
            )
            return None
        base_url = _camera_base_url(client)
        endpoints = camera_endpoints(base_url, token) if isinstance(base_url, str) else None
        if endpoints is None:
            self._warn_once(
                self._warned_missing_endpoint,
                printer_id,
                "Snapmaker U1 printer %s has no camera address; camera keepalive skipped",
            )
            return None
        return endpoints

    def _warn_once(self, seen: set[int], printer_id: int, message: str) -> None:
        if printer_id in seen:
            return
        seen.add(printer_id)
        logger.warning(message, printer_id)

    async def _ensure_started(self, printer_id: int, websocket_url: str, camera_url: str) -> None:
        controller = self._controllers.get(printer_id)
        if controller is None:
            controller = CameraController(
                printer_id,
                websocket_url,
                camera_url,
                self._http_client(),
                activate_fn=self._activate_fn,
                health_fn=self._health_fn,
            )
            self._controllers[printer_id] = controller
            await controller.start()
            return
        controller.websocket_url = websocket_url
        controller.camera_http_url = camera_url
        if not controller.keepalive_active():
            await controller.start()

    async def _stop_controller(self, printer_id: int) -> None:
        controller = self._controllers.get(printer_id)
        if controller is None:
            return
        try:
            await controller.stop()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "Failed to stop Snapmaker U1 camera keepalive for printer %s: %s",
                printer_id,
                _redacted_error(exc, limit=300),
            )
        self._controllers.pop(printer_id, None)

    async def _stop_all(self) -> None:
        for printer_id in list(self._controllers):
            await self._stop_controller(printer_id)


snapmaker_u1_camera_service = SnapmakerU1CameraService()
