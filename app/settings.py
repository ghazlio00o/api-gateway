from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlsplit


SERVICE_ENV_VARS = {
    "auth": "AUTH_SERVICE_URL",
    "catalogue": "CATALOG_SERVICE_URL",
    "inventory": "INVENTORY_SERVICE_URL",
    "orders": "ORDER_SERVICE_URL",
    "shipping": "SHIPPING_SERVICE_URL",
}

DEFAULT_SERVICE_URLS = {
    "auth": "http://127.0.0.1:8081",
    "catalogue": "http://127.0.0.1:8082",
    "inventory": "http://127.0.0.1:8083",
    "orders": "http://127.0.0.1:8084",
    "shipping": "http://127.0.0.1:8086",
}


def _positive_float(name: str, default: float, maximum: float) -> float:
    raw = os.getenv(name, str(default))
    try:
        value = float(raw)
    except ValueError as error:
        raise ValueError(f"{name} must be a number.") from error
    if value <= 0 or value > maximum:
        raise ValueError(f"{name} must be greater than 0 and at most {maximum}.")
    return value


def _positive_int(name: str, default: int, maximum: int) -> int:
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except ValueError as error:
        raise ValueError(f"{name} must be an integer.") from error
    if value <= 0 or value > maximum:
        raise ValueError(f"{name} must be greater than 0 and at most {maximum}.")
    return value


def _normalize_host(host: str) -> str:
    return host.strip().strip("[]").rstrip(".").lower()


def _validate_service_url(name: str, value: str, allowed_hosts: frozenset[str]) -> str:
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as error:
        raise ValueError(f"{name} is not a valid service URL.") from error

    if (
        parsed.scheme not in {"http", "https"}
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ValueError(f"{name} must be an HTTP(S) origin without credentials, path, query, or fragment.")

    if _normalize_host(hostname) not in allowed_hosts:
        raise ValueError(f"{name} host is not in GATEWAY_ALLOWED_SERVICE_HOSTS.")

    return value.rstrip("/")


def _validate_cors_origin(value: str) -> str:
    if value == "*":
        return value
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as error:
        raise ValueError("GATEWAY_CORS_ORIGINS contains an invalid origin.") from error
    if (
        parsed.scheme not in {"http", "https"}
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ValueError("GATEWAY_CORS_ORIGINS must contain HTTP(S) origins without credentials or paths.")
    return value.rstrip("/")


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    service_urls: dict[str, str]
    allowed_service_hosts: frozenset[str]
    cors_origins: tuple[str, ...]
    timeout_seconds: float
    readiness_timeout_seconds: float
    max_request_body_bytes: int
    dashboard_url: str | None = None

    @classmethod
    def from_env(cls) -> "Settings":
        allowed_hosts = frozenset(
            _normalize_host(host)
            for host in os.getenv(
                "GATEWAY_ALLOWED_SERVICE_HOSTS", "127.0.0.1,localhost,::1"
            ).split(",")
            if host.strip()
        )
        if not allowed_hosts:
            raise ValueError("GATEWAY_ALLOWED_SERVICE_HOSTS must contain at least one host.")

        service_urls = {
            service: _validate_service_url(
                env_name,
                os.getenv(env_name, DEFAULT_SERVICE_URLS[service]).strip(),
                allowed_hosts,
            )
            for service, env_name in SERVICE_ENV_VARS.items()
        }
        origins = tuple(
            _validate_cors_origin(origin.strip())
            for origin in os.getenv("GATEWAY_CORS_ORIGINS", "http://localhost:5173").split(",")
            if origin.strip()
        )
        dashboard = os.getenv("INVENTORY_DASHBOARD_URL", "").strip()
        return cls(
            dashboard_url=_validate_service_url("INVENTORY_DASHBOARD_URL", dashboard, allowed_hosts) if dashboard else None,
            host=os.getenv("GATEWAY_HOST", "127.0.0.1").strip(),
            port=_positive_int("GATEWAY_PORT", 8080, 65535),
            service_urls=service_urls,
            allowed_service_hosts=allowed_hosts,
            cors_origins=origins,
            timeout_seconds=_positive_float("GATEWAY_TIMEOUT_SECONDS", 5.0, 60.0),
            readiness_timeout_seconds=_positive_float("GATEWAY_READINESS_TIMEOUT_SECONDS", 1.0, 10.0),
            max_request_body_bytes=_positive_int("GATEWAY_MAX_REQUEST_BODY_BYTES", 2_097_152, 20_971_520),
        )
