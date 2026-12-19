from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from app.settings import Settings


HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
}
SENSITIVE_RESPONSE_HEADERS = {"server", "via", "x-powered-by", "x-aspnet-version"}
SUPPORTED_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
LOGGER = logging.getLogger("gateway.access")


def _request_headers(request: Request, request_id: str) -> list[tuple[bytes, bytes]]:
    blocked = set(HOP_BY_HOP_HEADERS)
    for name, value in request.headers.raw:
        if name.lower() == b"connection":
            blocked.update(token.strip().decode("latin1").lower() for token in value.split(b","))

    outgoing: list[tuple[bytes, bytes]] = []
    for name, value in request.headers.raw:
        lower = name.decode("latin1").lower()
        if (
            lower in blocked
            or lower.startswith("x-forwarded-")
            or lower in {"forwarded", "x-real-ip", "x-request-id"}
        ):
            continue
        outgoing.append((name, value))

    if request.client and request.client.host:
        outgoing.append((b"x-forwarded-for", request.client.host.encode("latin1", "replace")))
    outgoing.append((b"x-forwarded-proto", request.url.scheme.encode("ascii")))
    outgoing.append((b"x-request-id", request_id.encode("ascii")))
    return outgoing


def _target_path(service: str, path: str) -> str | None:
    if service == "catalogue":
        if not path or path == "products":
            return "/products"
        if path.startswith("products/"):
            return "/products" + path[len("products"):]
        return "/products/" + path

    if service == "shipping":
        if not path or path == "shipments":
            return "/api/shipments"
        if path.startswith("shipments/"):
            return "/api/shipments/" + path[len("shipments/"):]
        return "/api/shipments/" + path

    prefixes = {
        "auth": "/api/auth",
        "inventory": "/api/inventory",
        "orders": "/api/orders",
    }
    prefix = prefixes.get(service)
    if prefix is None:
        return None
    return prefix if not path else f"{prefix}/{path}"


def _public_location(service: str, base_url: str, location: str) -> str:
    upstream = urlsplit(base_url)
    destination = urlsplit(location)
    if not destination.scheme or not destination.netloc:
        return location
    if (destination.scheme, destination.hostname, destination.port) != (
        upstream.scheme,
        upstream.hostname,
        upstream.port,
    ):
        return location

    path = destination.path
    if service == "catalogue" and path == "/products":
        path = "/api/catalogue/products"
    elif service == "catalogue" and path.startswith("/products/"):
        path = "/api/catalogue" + path
    elif service == "shipping" and path == "/api/shipments":
        path = "/api/shipping/shipments"
    elif service == "shipping" and path.startswith("/api/shipments/"):
        path = "/api/shipping/shipments" + path[len("/api/shipments"):]

    return urlunsplit(("", "", path, destination.query, destination.fragment))


class BodyTooLarge(Exception):
    pass


async def _request_body(request: Request, max_bytes: int) -> bytes:
    declared_length = request.headers.get("content-length")
    if declared_length:
        try:
            if int(declared_length) > max_bytes:
                raise BodyTooLarge
        except ValueError as error:
            raise BodyTooLarge from error

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise BodyTooLarge
        chunks.append(chunk)
    return b"".join(chunks)


def _error(status_code: int, code: str, message: str, request_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}, "requestId": request_id},
        headers={"X-Request-ID": request_id},
    )


async def _probe_service(
    service: str,
    base_url: str,
    client: httpx.AsyncClient,
    timeout_seconds: float,
) -> tuple[str, dict[str, object]]:
    health_path = "/health/ready" if service == "inventory" else "/health"
    try:
        response = await client.get(
            base_url + health_path,
            timeout=httpx.Timeout(timeout_seconds),
            headers={"Accept": "application/json"},
        )
        if response.status_code < 500:
            return service, {"status": "reachable", "httpStatus": response.status_code}
        return service, {"status": "unavailable", "httpStatus": response.status_code}
    except httpx.TimeoutException:
        return service, {"status": "unavailable", "reason": "timeout"}
    except httpx.RequestError:
        return service, {"status": "unavailable", "reason": "connection_error"}


def create_app(
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    config = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(config.timeout_seconds),
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
            follow_redirects=False,
            transport=transport,
        )
        try:
            yield
        finally:
            await app.state.http_client.aclose()

    app = FastAPI(title="MSOA API Gateway", version="1.0.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(config.cors_origins),
        allow_credentials=False,
        allow_methods=SUPPORTED_METHODS,
        allow_headers=["Authorization", "Content-Type", "Accept", "X-Request-ID", "Idempotency-Key"],
        expose_headers=["X-Request-ID"],
    )

    @app.middleware("http")
    async def add_request_id_and_access_log(request: Request, call_next):
        request_id = str(uuid.uuid4())
        request.state.request_id = request_id
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as error:
            LOGGER.error(
                json.dumps(
                    {
                        "event": "request_error",
                        "requestId": request_id,
                        "method": request.method,
                        "path": request.url.path,
                        "errorType": type(error).__name__,
                    },
                    separators=(",", ":"),
                )
            )
            raise
        response.headers["X-Request-ID"] = request_id
        LOGGER.info(
            json.dumps(
                {
                    "event": "request_complete",
                    "requestId": request_id,
                    "method": request.method,
                    "path": request.url.path,
                    "status": response.status_code,
                    "durationMs": round((time.perf_counter() - started) * 1000, 2),
                },
                separators=(",", ":"),
            )
        )
        return response

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "gateway"}

    @app.get("/health/ready")
    async def readiness(request: Request):
        checks = await asyncio.gather(
            *(
                _probe_service(
                    service,
                    base_url,
                    request.app.state.http_client,
                    config.readiness_timeout_seconds,
                )
                for service, base_url in config.service_urls.items()
            )
        )
        dependencies = dict(checks)
        ready = all(result["status"] == "reachable" for result in dependencies.values())
        return JSONResponse(
            status_code=200 if ready else 503,
            content={
                "status": "ready" if ready else "not_ready",
                "service": "gateway",
                "dependencies": dependencies,
            },
        )

    async def proxy(request: Request, service: str, path: str = "") -> Response:
        request_id = request.state.request_id
        base_url = config.service_urls.get(service)
        target_path = _target_path(service, path)
        if service == "dashboard" and path == "inventory" and request.method == "GET" and config.dashboard_url:
            if len(request.headers.getlist("authorization")) != 1:
                return _error(401, "UNAUTHORIZED", "One dashboard credential required.", request_id)
            base_url = config.dashboard_url
            target_path = "/api/dashboard/inventory"
        if base_url is None or target_path is None:
            return _error(404, "SERVICE_NOT_FOUND", "Gateway service route not found.", request_id)

        try:
            body = await _request_body(request, config.max_request_body_bytes)
        except BodyTooLarge:
            return _error(413, "REQUEST_TOO_LARGE", "Request body exceeds the Gateway limit.", request_id)

        encoded_path = quote(target_path, safe="/%:@-._~!$&'()*+,;=%")
        target_url = httpx.URL(base_url).copy_with(
            path=encoded_path,
            query=None if service == "dashboard" and not request.url.query else request.url.query.encode("ascii"),
        )
        try:
            upstream = await request.app.state.http_client.request(
                method=request.method,
                url=target_url,
                headers=_request_headers(request, request_id),
                content=body,
            )
        except httpx.TimeoutException:
            return _error(504, "GATEWAY_TIMEOUT", "Upstream service timed out.", request_id)
        except httpx.ConnectError:
            return _error(503, "UPSTREAM_UNAVAILABLE", "Upstream service is unavailable.", request_id)
        except httpx.RequestError:
            return _error(502, "UPSTREAM_REQUEST_FAILED", "Gateway could not complete the upstream request.", request_id)

        response = Response(content=upstream.content, status_code=upstream.status_code)
        blocked = set(HOP_BY_HOP_HEADERS) | SENSITIVE_RESPONSE_HEADERS | {
            "content-encoding",
            "access-control-allow-origin",
            "access-control-allow-credentials",
            "access-control-allow-methods",
            "access-control-allow-headers",
            "access-control-expose-headers",
        }
        for name, value in upstream.headers.raw:
            if name.lower() == b"connection":
                blocked.update(token.strip().decode("latin1").lower() for token in value.split(b","))
        for name, value in upstream.headers.multi_items():
            if name.lower() not in blocked:
                if name.lower() == "location":
                    value = _public_location(service, base_url, value)
                response.headers.append(name, value)
            elif name.lower() == "content-length" and request.method == "HEAD":
                response.headers["content-length"] = value
        response.headers["X-Request-ID"] = request_id
        return response

    @app.api_route("/api/{service}", methods=SUPPORTED_METHODS)
    async def proxy_root(service: str, request: Request):
        return await proxy(request, service)

    @app.api_route("/api/{service}/{path:path}", methods=SUPPORTED_METHODS)
    async def proxy_path(service: str, path: str, request: Request):
        return await proxy(request, service, path)

    return app


app = create_app()
