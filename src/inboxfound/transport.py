"""HTTP transport primitives (zero-dependency urllib + optional httpx async)."""

from __future__ import annotations

import asyncio
import socket
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from .exceptions import InboxFoundError, TimeoutError as InboxFoundTimeoutError


@dataclass(frozen=True)
class TransportRequest:
    """Immutable HTTP request passed to a sync or async transport."""

    method: str
    url: str
    headers: dict[str, str]
    body: bytes | None = None
    timeout: float = 45.0


@dataclass(frozen=True)
class TransportResponse:
    """Immutable HTTP response returned from a sync or async transport."""

    status_code: int
    headers: dict[str, str]
    body: bytes


SyncTransport = Callable[[TransportRequest], TransportResponse]
AsyncTransport = Callable[[TransportRequest], Awaitable[TransportResponse]]


class UrllibTransport:
    """Zero-dependency synchronous HTTP transport backed by Python stdlib urllib."""

    def __init__(self, *, ssl_context: ssl.SSLContext | None = None) -> None:
        self._ssl_context = ssl_context or ssl.create_default_context()

    def __call__(self, request: TransportRequest) -> TransportResponse:
        req = urllib.request.Request(
            url=request.url,
            data=request.body,
            headers=request.headers,
            method=request.method,
        )
        try:
            with urllib.request.urlopen(
                req,
                timeout=request.timeout,
                context=self._ssl_context,
            ) as resp:
                status = int(getattr(resp, "status", resp.getcode()))
                headers = {k.lower(): v for k, v in resp.headers.items()}
                body = resp.read()
                return TransportResponse(status_code=status, headers=headers, body=body)
        except urllib.error.HTTPError as exc:
            headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            try:
                body = exc.read()
            finally:
                exc.close()
            return TransportResponse(status_code=int(exc.code), headers=headers, body=body)
        except (socket.timeout, TimeoutError) as exc:
            raise InboxFoundTimeoutError(
                f"Request to {request.url} timed out after {request.timeout}s",
                code="request_timeout",
            ) from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (socket.timeout, TimeoutError)):
                raise InboxFoundTimeoutError(
                    f"Request to {request.url} timed out after {request.timeout}s",
                    code="request_timeout",
                ) from exc
            raise InboxFoundError(
                f"Network error calling {request.url}: {exc.reason}",
                code="network_error",
            ) from exc
        except OSError as exc:
            raise InboxFoundError(
                f"I/O error calling {request.url}: {exc}",
                code="network_error",
            ) from exc

    def close(self) -> None:
        """No-op for interface parity."""


class DefaultAsyncTransport:
    """Async HTTP transport using optional `httpx.AsyncClient` with stdlib `asyncio.to_thread` fallback."""

    def __init__(
        self,
        *,
        use_httpx: bool = True,
        sync_fallback: SyncTransport | None = None,
    ) -> None:
        self._sync_fallback: SyncTransport = sync_fallback or UrllibTransport()
        self._httpx_module: Any = None
        self._httpx_client: Any = None
        if use_httpx:
            try:
                import httpx  # type: ignore[import-not-found]

                self._httpx_module = httpx
            except ImportError:
                self._httpx_module = None

    @property
    def backend(self) -> str:
        return "httpx" if self._httpx_module is not None else "urllib_thread"

    async def __call__(self, request: TransportRequest) -> TransportResponse:
        if self._httpx_module is None:
            return await asyncio.to_thread(self._sync_fallback, request)

        httpx = self._httpx_module
        if self._httpx_client is None:
            self._httpx_client = httpx.AsyncClient()

        try:
            resp = await self._httpx_client.request(
                method=request.method,
                url=request.url,
                headers=request.headers,
                content=request.body,
                timeout=request.timeout,
            )
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return TransportResponse(
                status_code=int(resp.status_code),
                headers=headers,
                body=bytes(resp.content),
            )
        except httpx.TimeoutException as exc:
            raise InboxFoundTimeoutError(
                f"Request to {request.url} timed out after {request.timeout}s",
                code="request_timeout",
            ) from exc
        except httpx.HTTPError as exc:
            raise InboxFoundError(
                f"Network error calling {request.url}: {exc}",
                code="network_error",
            ) from exc

    async def aclose(self) -> None:
        if self._httpx_client is not None:
            client = self._httpx_client
            self._httpx_client = None
            await client.aclose()
