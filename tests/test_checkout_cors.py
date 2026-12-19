import httpx
from fastapi.testclient import TestClient

from app.main import create_app


def test_checkout_preflight_allows_only_configured_origin_and_headers(monkeypatch):
    monkeypatch.setenv("GATEWAY_CORS_ORIGINS", "http://localhost:5173")
    monkeypatch.setenv("INVENTORY_SERVICE_URL", "http://127.0.0.1:8083")
    monkeypatch.setenv("GATEWAY_ALLOWED_SERVICE_HOSTS", "127.0.0.1,localhost,::1")

    def no_upstream(_request):
        raise AssertionError("Preflight must be handled by Gateway")

    headers = {
        "Origin": "http://localhost:5173",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type,idempotency-key",
    }
    with TestClient(create_app(transport=httpx.MockTransport(no_upstream))) as client:
        allowed = client.options("/api/orders", headers=headers)
        denied_origin = client.options(
            "/api/orders", headers={**headers, "Origin": "https://unexpected.example"}
        )
        denied_header = client.options(
            "/api/orders",
            headers={**headers, "Access-Control-Request-Headers": "x-unapproved"},
        )
        denied_method = client.options(
            "/api/orders",
            headers={**headers, "Access-Control-Request-Method": "TRACE"},
        )

    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == headers["Origin"]
    assert "idempotency-key" in {
        name.strip().lower()
        for name in allowed.headers["access-control-allow-headers"].split(",")
    }
    assert "access-control-allow-credentials" not in allowed.headers
    assert denied_origin.status_code == 400
    assert "access-control-allow-origin" not in denied_origin.headers
    assert denied_header.status_code == 400
    assert denied_method.status_code == 400
