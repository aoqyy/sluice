"""Request observability and process-local admission control."""

import asyncio
from collections import Counter, defaultdict
import json
import logging
import math
import os
import time
from uuid import uuid4

from starlette.responses import Response


_LOGGER = logging.getLogger(__name__)
_REQUEST_ID_HEADER = b"x-request-id"
_KNOWN_PATHS = frozenset(
    {
        "/health",
        "/health/ready",
        "/metrics",
        "/v1/models",
        "/v1/chat/completions",
        "/v1/responses",
    }
)
_SAFE_METHODS = frozenset(
    {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
)
_MAX_PATH_LENGTH = 256


def request_id(request) -> str | None:
    """Return the ID assigned to a request by :class:`RequestIDMiddleware`."""
    return getattr(request.state, "request_id", None)


class Metrics:
    """Asynchronously safe in-memory HTTP counters and duration aggregates."""

    def __init__(self):
        self._lock = asyncio.Lock()
        self._requests = Counter()
        self._duration_count = Counter()
        self._duration_sum = defaultdict(float)
        self._inflight = 0

    async def record(self, method: str, path: str, status: int, duration: float):
        labels = (method, path, status)
        async with self._lock:
            self._requests[labels] += 1
            duration_labels = (method, path)
            self._duration_count[duration_labels] += 1
            self._duration_sum[duration_labels] += duration

    async def change_inflight(self, amount: int):
        async with self._lock:
            self._inflight = max(0, self._inflight + amount)

    async def render(self) -> str:
        async with self._lock:
            requests = tuple(self._requests.items())
            duration_count = tuple(self._duration_count.items())
            duration_sum = tuple(self._duration_sum.items())
            inflight = self._inflight

        lines = [
            "# HELP sluice_http_requests_total Total HTTP requests.",
            "# TYPE sluice_http_requests_total counter",
        ]
        for (method, path, status), count in sorted(requests):
            lines.append(
                "sluice_http_requests_total"
                f'{{method="{_prom_escape(method)}",path="{_prom_escape(path)}",'
                f'status="{status}"}} {count}'
            )
        lines.extend(
            [
                "# HELP sluice_http_request_duration_seconds_sum "
                "Total HTTP request duration in seconds.",
                "# TYPE sluice_http_request_duration_seconds_sum counter",
            ]
        )
        for (method, path), value in sorted(duration_sum):
            lines.append(
                "sluice_http_request_duration_seconds_sum"
                f'{{method="{_prom_escape(method)}",path="{_prom_escape(path)}"}} '
                f"{value:.9f}"
            )
        lines.extend(
            [
                "# HELP sluice_http_request_duration_seconds_count "
                "Number of HTTP request duration observations.",
                "# TYPE sluice_http_request_duration_seconds_count counter",
            ]
        )
        for (method, path), count in sorted(duration_count):
            lines.append(
                "sluice_http_request_duration_seconds_count"
                f'{{method="{_prom_escape(method)}",path="{_prom_escape(path)}"}} '
                f"{count}"
            )
        lines.extend(
            [
                "# HELP sluice_http_requests_in_flight Current admitted HTTP requests.",
                "# TYPE sluice_http_requests_in_flight gauge",
                f"sluice_http_requests_in_flight {inflight}",
            ]
        )
        return "\n".join(lines) + "\n"


class AdmissionController:
    """Bound active requests and optionally apply a process-local token bucket."""

    def __init__(self, max_concurrent: int, requests_per_second: float):
        self.max_concurrent = max_concurrent
        self.requests_per_second = requests_per_second
        self._active = 0
        self._tokens = max(1.0, requests_per_second)
        self._updated_at = time.monotonic()
        self._lock = asyncio.Lock()

    @classmethod
    def from_environment(cls):
        try:
            max_concurrent = int(os.environ.get("SLUICE_MAX_CONCURRENT_REQUESTS", "64"))
            requests_per_second = float(
                os.environ.get("SLUICE_REQUESTS_PER_SECOND", "0")
            )
        except ValueError:
            raise ValueError("Invalid Sluice admission limit environment setting.") from None
        if max_concurrent < 1 or not math.isfinite(requests_per_second) or requests_per_second < 0:
            raise ValueError("Invalid Sluice admission limit environment setting.")
        return cls(max_concurrent, requests_per_second)

    async def try_acquire(self) -> bool:
        async with self._lock:
            if self._active >= self.max_concurrent:
                return False
            if self.requests_per_second > 0:
                now = time.monotonic()
                capacity = max(1.0, self.requests_per_second)
                self._tokens = min(
                    capacity,
                    self._tokens
                    + (now - self._updated_at) * self.requests_per_second,
                )
                self._updated_at = now
                if self._tokens < 1:
                    return False
                self._tokens -= 1
            self._active += 1
            return True

    async def release(self) -> int:
        async with self._lock:
            self._active = max(0, self._active - 1)
            return self._active

    async def active(self) -> int:
        async with self._lock:
            return self._active


class Observability:
    """Per-lifespan metrics and request admission state."""

    def __init__(self):
        self.metrics = Metrics()
        self.admission = AdmissionController.from_environment()


class RequestIDMiddleware:
    """ASGI middleware for request IDs, admission, metrics, and safe logs."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id_value = uuid4().hex
        method = _safe_method(scope.get("method", ""))
        path = _safe_path(scope.get("path", "/"))
        started = time.perf_counter()
        scope.setdefault("state", {})["request_id"] = request_id_value
        application = scope.get("app", self.app)
        state = getattr(application, "state", None)
        observability = getattr(state, "observability", None)
        status = 500
        acquired = False

        async def send_with_request_id(message):
            if message["type"] == "http.response.start":
                nonlocal status
                status = message["status"]
                headers = list(message.get("headers", []))
                if not any(name.lower() == _REQUEST_ID_HEADER for name, _ in headers):
                    headers.append(
                        (_REQUEST_ID_HEADER, request_id_value.encode("ascii"))
                    )
                message = dict(message, headers=headers)
            await send(message)

        async def finish():
            nonlocal status
            duration = time.perf_counter() - started
            if observability is not None:
                if acquired:
                    await observability.admission.release()
                    await observability.metrics.change_inflight(-1)
                await observability.metrics.record(method, path, status, duration)
            _LOGGER.info(
                json.dumps(
                    {
                        "event": "http_request",
                        "request_id": request_id_value,
                        "method": method,
                        "path": path,
                        "status": status,
                        "duration_ms": round(duration * 1000, 3),
                    },
                    separators=(",", ":"),
                )
            )

        try:
            if observability is not None:
                acquired = await observability.admission.try_acquire()
                if acquired:
                    await observability.metrics.change_inflight(1)
                else:
                    status = 503
                    response = Response(
                        content='{"detail":"Request capacity unavailable."}',
                        status_code=503,
                        media_type="application/json",
                        headers={"X-Request-ID": request_id_value},
                    )
                    await response(scope, receive, send_with_request_id)
                    return

            await self.app(scope, receive, send_with_request_id)
        finally:
            await finish()


def _safe_path(path: str) -> str:
    """Keep labels limited to known routes and bounded in length."""
    if not isinstance(path, str) or len(path) > _MAX_PATH_LENGTH:
        return "/unknown"
    return path if path in _KNOWN_PATHS else "/unknown"


def _safe_method(method: str) -> str:
    normalized = (
        method.upper() if isinstance(method, str) and method.isascii() else ""
    )
    return normalized if normalized in _SAFE_METHODS else "OTHER"


def _prom_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')

