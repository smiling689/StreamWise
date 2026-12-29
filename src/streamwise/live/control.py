"""Unified control interface for the live demo.

All dynamic frontends use the same HTTP/JSON contract:

* ``GET  /api/v1/state`` -> current rate, elapsed time and rate history
* ``POST /api/v1/rate``  -> ``{"mbps": <number>}`` changes the shared link rate

The browser dashboard, the ``streamwise-live rate/status`` commands and tests all go
through these helpers; the static server/experiment code is untouched.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast
from urllib.parse import urlsplit

from streamwise.live.shaper import LiveShaperFactory
from streamwise.live.trace import LiveBandwidthTrace

log = logging.getLogger(__name__)

MIN_RATE_MBPS = 0.0
MAX_RATE_MBPS = 40.0
API_VERSION = 1
MAX_REQUEST_BODY = 4096


class LiveControlError(RuntimeError):
    """Raised when the local control endpoint cannot be reached or rejects a command."""


def validate_rate(mbps: Any) -> float:
    """Validate a user-supplied rate in Mbit/s."""
    if isinstance(mbps, bool):
        raise ValueError("rate must be a number (Mbit/s)")
    try:
        rate = float(mbps)
    except (TypeError, ValueError) as exc:
        raise ValueError("rate must be a number (Mbit/s)") from exc
    if not math.isfinite(rate) or not MIN_RATE_MBPS <= rate <= MAX_RATE_MBPS:
        raise ValueError(f"rate must be between {MIN_RATE_MBPS:g} and {MAX_RATE_MBPS:g} Mbit/s")
    return rate


class RateController:
    """Shared control object used by HTTP, CLI and tests."""

    def __init__(self, trace: LiveBandwidthTrace, shaper: LiveShaperFactory) -> None:
        self.trace = trace
        self.shaper = shaper
        self._in_flight_provider: Callable[[], dict[str, dict[str, Any]]] | None = None

    def set_in_flight_provider(
        self, provider: Callable[[], dict[str, dict[str, Any]]] | None
    ) -> None:
        """Register an optional callback returning currently transmitting segments."""
        self._in_flight_provider = provider

    def state(self) -> dict[str, Any]:
        state: dict[str, Any] = {
            "version": API_VERSION,
            "started_at": self.trace.started_at,
            "elapsed_s": round(self.trace.elapsed(), 3),
            "configured_mbps": round(self.trace.current_mbps(), 3),
            "rate_history": [
                {"t": round(t, 3), "mbps": round(mbps, 3)} for t, mbps in self.trace.history()
            ],
        }
        if self._in_flight_provider is not None:
            state["in_flight"] = self._in_flight_provider()
        return state

    def set_rate(self, mbps: Any) -> dict[str, Any]:
        rate = validate_rate(mbps)
        self.shaper.set_rate(rate)
        return {"ok": True, **self.state()}


class RunningHTTPServer:
    """A background :class:`ThreadingHTTPServer` with a clean shutdown."""

    def __init__(self, httpd: ThreadingHTTPServer, thread: threading.Thread, host: str, port: int):
        self.httpd = httpd
        self.thread = thread
        self.host = host
        self.port = port
        display_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
        self.url = f"http://{display_host}:{port}"

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.httpd.shutdown()
        with contextlib.suppress(Exception):
            self.httpd.server_close()
        if self.thread.is_alive():
            self.thread.join(timeout=2.0)


class ControlHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], controller: RateController) -> None:
        self.controller = controller
        super().__init__(address, _ControlHandler)


class _ControlHandler(BaseHTTPRequestHandler):
    server_version = "StreamWiseLive/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        log.debug("%s - %s", self.address_string(), fmt % args)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - http.server naming
        path = urlsplit(self.path).path
        server = cast(ControlHTTPServer, self.server)
        if path == "/api/v1/state":
            self._send_json(HTTPStatus.OK, server.controller.state())
            return
        if path == "/api/v1/health":
            self._send_json(HTTPStatus.OK, {"ok": True})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 - http.server naming
        path = urlsplit(self.path).path
        server = cast(ControlHTTPServer, self.server)
        if path != "/api/v1/rate":
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length < 0 or length > MAX_REQUEST_BODY:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid body size"})
            return
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid JSON"})
            return
        if not isinstance(body, dict) or "mbps" not in body:
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"ok": False, "error": 'expected {"mbps": <number>}'}
            )
            return
        try:
            state = server.controller.set_rate(body["mbps"])
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        self._send_json(HTTPStatus.OK, state)


def start_control_server(
    controller: RateController, host: str = "127.0.0.1", port: int = 9100
) -> RunningHTTPServer:
    httpd = ControlHTTPServer((host, port), controller)
    actual_host, actual_port = httpd.server_address[:2]
    thread = threading.Thread(
        target=httpd.serve_forever,
        kwargs={"poll_interval": 0.2},
        name="streamwise-live-control",
        daemon=True,
    )
    thread.start()
    log.info("live control API listening on http://%s:%d", actual_host, actual_port)
    return RunningHTTPServer(httpd, thread, str(actual_host), int(actual_port))


def _base_url(endpoint: str) -> str:
    return endpoint.rstrip("/")


def _request_json(
    url: str, payload: dict[str, Any] | None = None, *, timeout: float = 2.0
) -> dict[str, Any]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        message = str(exc)
        with contextlib.suppress(Exception):
            detail = json.loads(exc.read().decode("utf-8"))
            if isinstance(detail, dict) and detail.get("error"):
                message = f"{exc.code} {detail['error']}"
        raise LiveControlError(f"control endpoint returned {message}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise LiveControlError(f"cannot reach control endpoint {url}: {exc}") from exc
    if not isinstance(body, dict):
        raise LiveControlError("control endpoint returned a non-object response")
    return body


def fetch_state(endpoint: str, *, timeout: float = 2.0) -> dict[str, Any]:
    return _request_json(f"{_base_url(endpoint)}/api/v1/state", timeout=timeout)


def send_rate(endpoint: str, mbps: float, *, timeout: float = 2.0) -> dict[str, Any]:
    rate = validate_rate(mbps)
    return _request_json(f"{_base_url(endpoint)}/api/v1/rate", {"mbps": rate}, timeout=timeout)


async def wait_for_control(endpoint: str, timeout: float = 10.0) -> dict[str, Any]:
    """Poll ``endpoint`` until it answers or ``timeout`` expires."""
    deadline = asyncio.get_running_loop().time() + timeout
    last_error: Exception | None = None
    while asyncio.get_running_loop().time() < deadline:
        try:
            return await asyncio.to_thread(fetch_state, endpoint, timeout=0.5)
        except LiveControlError as exc:
            last_error = exc
            await asyncio.sleep(0.1)
    raise LiveControlError(f"control endpoint {endpoint} did not become ready: {last_error}")
