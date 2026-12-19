import pytest

from app.settings import Settings


def test_settings_defaults_to_local_service_allowlist(monkeypatch):
    for name in (
        "AUTH_SERVICE_URL",
        "CATALOG_SERVICE_URL",
        "INVENTORY_SERVICE_URL",
        "ORDER_SERVICE_URL",
        "SHIPPING_SERVICE_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("GATEWAY_ALLOWED_SERVICE_HOSTS", raising=False)

    config = Settings.from_env()

    assert config.port == 8080
    assert config.service_urls["inventory"] == "http://127.0.0.1:8083"
    assert "127.0.0.1" in config.allowed_service_hosts


@pytest.mark.parametrize(
    "url",
    [
        "http://attacker.example:8082",
        "http://user:password@127.0.0.1:8082",
        "http://127.0.0.1:8082/products",
        "http://127.0.0.1:8082?target=elsewhere",
        "file:///tmp/catalogue",
    ],
)
def test_rejects_unsafe_or_unallowlisted_upstream_urls(monkeypatch, url):
    monkeypatch.setenv("GATEWAY_ALLOWED_SERVICE_HOSTS", "127.0.0.1,localhost,::1")
    monkeypatch.setenv("CATALOG_SERVICE_URL", url)

    with pytest.raises(ValueError):
        Settings.from_env()


def test_rejects_invalid_timeout(monkeypatch):
    monkeypatch.setenv("GATEWAY_TIMEOUT_SECONDS", "0")

    with pytest.raises(ValueError, match="GATEWAY_TIMEOUT_SECONDS"):
        Settings.from_env()


def test_rejects_cors_entries_that_are_not_origins(monkeypatch):
    monkeypatch.setenv("GATEWAY_CORS_ORIGINS", "http://localhost:5173/api")

    with pytest.raises(ValueError, match="GATEWAY_CORS_ORIGINS"):
        Settings.from_env()
