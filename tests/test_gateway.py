from __future__ import annotations

import json
import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.settings import DEFAULT_SERVICE_URLS, Settings


def settings(**overrides) -> Settings:
    values = {
        "host": "127.0.0.1",
        "port": 8080,
        "service_urls": dict(DEFAULT_SERVICE_URLS),
        "allowed_service_hosts": frozenset({"127.0.0.1", "localhost", "::1"}),
        "cors_origins": ("http://localhost:5173",),
        "timeout_seconds": 0.2,
        "readiness_timeout_seconds": 0.1,
        "max_request_body_bytes": 1024,
    }
    values.update(overrides)
    return Settings(**values)


def test_inventory_route_preserves_method_query_json_and_authorization_header():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json={"success": True}, headers={"X-Service": "inventory"})

    app = create_app(settings(), httpx.MockTransport(handler))
    with TestClient(app) as client:
        response = client.post(
            "/api/inventory/reserve?dryRun=1",
            json={"orderId": "order-1", "items": [{"productId": 1, "quantity": 2}]},
            headers={"Authorization": "Bearer user-token"},
        )

    assert response.status_code == 201
    assert response.json() == {"success": True}
    assert response.headers["X-Service"] == "inventory"
    assert seen[0].method == "POST"
    assert seen[0].url.path == "/api/inventory/reserve"
    assert seen[0].url.query == b"dryRun=1"
    assert json.loads(seen[0].content) == {
        "orderId": "order-1",
        "items": [{"productId": 1, "quantity": 2}],
    }
    assert seen[0].headers["authorization"] == "Bearer user-token"


def test_catalogue_and_shipping_aliases_map_to_documented_service_paths():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    app = create_app(settings(), httpx.MockTransport(handler))
    with TestClient(app) as client:
        assert client.get("/api/catalogue/products/42").status_code == 200
        assert client.get("/api/shipping/order/order-1").status_code == 200

    assert seen[0].url.path == "/products/42"
    assert seen[1].url.path == "/api/shipments/order/order-1"


@pytest.mark.parametrize(
    ("method", "public_path", "upstream_path"),
    [
        ("GET", "/api/inventory/1", "/api/inventory/1"),
        ("HEAD", "/api/catalogue/products/42", "/products/42"),
        ("POST", "/api/inventory/check", "/api/inventory/check"),
        ("POST", "/api/inventory/reserve", "/api/inventory/reserve"),
        ("POST", "/api/inventory/release", "/api/inventory/release"),
        ("POST", "/api/auth/login", "/api/auth/login"),
        ("PATCH", "/api/orders/42/status", "/api/orders/42/status"),
    ],
)
def test_documented_service_paths_and_methods_are_forwarded(method, public_path, upstream_path):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    app = create_app(settings(), httpx.MockTransport(handler))
    with TestClient(app) as client:
        response = client.request(method, public_path)

    assert response.status_code == 200
    assert seen[0].method == method
    assert seen[0].url.path == upstream_path


def test_upstream_http_error_status_body_and_content_type_are_preserved():
    app = create_app(
        settings(),
        httpx.MockTransport(
            lambda _request: httpx.Response(
                409,
                json={"code": "INSUFFICIENT_STOCK", "message": "Not enough stock."},
            )
        ),
    )
    with TestClient(app) as client:
        response = client.post("/api/inventory/reserve", json={"items": []})

    assert response.status_code == 409
    assert response.json() == {"code": "INSUFFICIENT_STOCK", "message": "Not enough stock."}
    assert response.headers["content-type"].startswith("application/json")


def test_internal_absolute_location_is_rewritten_to_gateway_path():
    app = create_app(
        settings(),
        httpx.MockTransport(
            lambda _request: httpx.Response(
                302,
                headers={"Location": "http://127.0.0.1:8082/products/42"},
            )
        ),
    )
    with TestClient(app) as client:
        response = client.get("/api/catalogue/products/42", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == "/api/catalogue/products/42"


def test_response_hop_by_hop_and_server_fingerprint_headers_are_removed():
    app = create_app(
        settings(),
        httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                headers={
                    "Connection": "X-Private-Upstream",
                    "X-Private-Upstream": "internal",
                    "Server": "private-server-version",
                    "X-Powered-By": "private-runtime",
                },
            )
        ),
    )
    with TestClient(app) as client:
        response = client.get("/api/orders")

    assert response.status_code == 200
    assert "x-private-upstream" not in response.headers
    assert "private-server-version" not in response.headers.values()
    assert "x-powered-by" not in response.headers


def test_head_response_keeps_representation_content_length():
    app = create_app(
        settings(),
        httpx.MockTransport(
            lambda _request: httpx.Response(200, headers={"Content-Length": "321"})
        ),
    )
    with TestClient(app) as client:
        response = client.head("/api/catalogue/products/42")

    assert response.status_code == 200
    assert response.content == b""
    assert response.headers["content-length"] == "321"


def test_connection_error_returns_service_unavailable():
    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("private upstream detail")

    app = create_app(settings(), httpx.MockTransport(handler))
    with TestClient(app) as client:
        response = client.get("/api/catalogue/products")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "UPSTREAM_UNAVAILABLE"
    assert "private upstream detail" not in response.text


def test_timeout_returns_gateway_timeout():
    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("private timeout detail")

    app = create_app(settings(), httpx.MockTransport(handler))
    with TestClient(app) as client:
        response = client.get("/api/orders/order-1")

    assert response.status_code == 504
    assert response.json()["error"]["code"] == "GATEWAY_TIMEOUT"
    assert "private timeout detail" not in response.text


def test_hop_by_hop_and_spoofed_forwarding_headers_are_not_forwarded():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    app = create_app(settings(), httpx.MockTransport(handler))
    with TestClient(app) as client:
        response = client.get(
            "/api/auth/me",
            headers={
                "Connection": "X-Internal-Test",
                "X-Internal-Test": "blocked-by-connection-token",
                "X-Forwarded-For": "203.0.113.1",
                "Forwarded": "for=203.0.113.1",
            },
        )

    assert response.status_code == 200
    assert "x-internal-test" not in seen[0].headers
    assert "forwarded" not in seen[0].headers
    assert seen[0].headers["x-forwarded-for"] == "testclient"
    assert response.headers["x-request-id"]


def test_request_body_limit_returns_413_without_calling_upstream():
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200)

    app = create_app(settings(max_request_body_bytes=4), httpx.MockTransport(handler))
    with TestClient(app) as client:
        response = client.post("/api/orders", content=b"12345")

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "REQUEST_TOO_LARGE"
    assert calls == 0


def test_unknown_service_route_is_not_forwarded():
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200)

    app = create_app(settings(), httpx.MockTransport(handler))
    with TestClient(app) as client:
        response = client.get("/api/payments")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "SERVICE_NOT_FOUND"
    assert calls == 0


def test_readiness_uses_only_non_mutating_health_gets_and_reports_dependencies():
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        return httpx.Response(404)

    app = create_app(settings(), httpx.MockTransport(handler))
    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    assert requested.count("/health/ready") == 1
    assert requested.count("/health") == 4


def test_readiness_fails_when_a_dependency_returns_server_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503 if request.url.port == 8083 else 204)

    app = create_app(settings(), httpx.MockTransport(handler))
    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"
    assert response.json()["dependencies"]["inventory"]["status"] == "unavailable"


def test_cors_is_limited_to_configured_origin():
    app = create_app(settings(), httpx.MockTransport(lambda _request: httpx.Response(200)))
    with TestClient(app) as client:
        allowed = client.get("/health", headers={"Origin": "http://localhost:5173"})
        denied = client.get("/health", headers={"Origin": "https://unexpected.example"})

    assert allowed.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert "access-control-allow-origin" not in denied.headers


def test_liveness_does_not_probe_dependencies():
    def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("liveness must not contact upstream services")

    app = create_app(settings(), httpx.MockTransport(handler))
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "gateway"}


def test_access_logs_do_not_include_query_or_authorization(caplog):
    app = create_app(settings(), httpx.MockTransport(lambda _request: httpx.Response(200)))
    caplog.set_level(logging.INFO, logger="gateway.access")
    with TestClient(app) as client:
        response = client.get(
            "/api/auth/me?access_token=query-secret-value",
            headers={"Authorization": "Bearer header-secret-value"},
        )

    assert response.status_code == 200
    assert "query-secret-value" not in caplog.text
    assert "header-secret-value" not in caplog.text
