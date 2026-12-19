# API Gateway

A stateless FastAPI and HTTPX reverse proxy for the local microservices lab. It forwards existing routes and optionally exposes Inventory's read-only dashboard. Each upstream owns its data and authorization decisions. The Gateway needs no database, migrations, broker or Docker service of its own.

## Install and run

Use PowerShell and Python 3.11 for the direct requirements path validated in the clean-release check. From the repository root:

```powershell
python -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -r requirements-dev.txt
& $py -m pip check
& $py -m pytest -q
$env:INVENTORY_SERVICE_URL = 'http://127.0.0.1:8083'
$env:INVENTORY_DASHBOARD_URL = 'http://127.0.0.1:58114'
& $py -m uvicorn app.main:app --host 127.0.0.1 --port 58080 --no-access-log
```

For runtime only install `requirements.txt`. For the alternative Windows CPython 3.14 x64 environment, install `requirements-windows-py314.lock.txt` in a new environment with `--only-binary=:all: --require-hashes`. That lock includes test dependencies. Stop Uvicorn with Ctrl+C. The example uses 58080. The Gateway configuration defaults to 8080. Pass bind settings explicitly to Uvicorn.

## Routing and dependencies

Export settings in the process environment. `.env.example` lists example origins. The application does not load this file automatically.

| Public route | Origin variable | Default local port | Upstream |
| --- | --- | ---: | --- |
| /api/auth/* | AUTH_SERVICE_URL | 8081 | /api/auth/* |
| /api/catalogue/products[/id] | CATALOG_SERVICE_URL | 8082 | /products[/id] |
| /api/inventory/* | INVENTORY_SERVICE_URL | 8083 | /api/inventory/* |
| /api/orders/* | ORDER_SERVICE_URL | 8084 | /api/orders/* |
| /api/shipping/* | SHIPPING_SERVICE_URL | 8086 | /api/shipments/* |
| GET /api/dashboard/inventory | INVENTORY_DASHBOARD_URL | Disabled until set | /api/dashboard/inventory |

Start Inventory and its dashboard independently for live checks. The Inventory package supplies the PostgreSQL and Kafka Compose configuration. The other services are team dependencies. GET `/health` checks the Gateway process. GET `/health/ready` probes the configured team services and can return 503 while Inventory is reachable. Verify the optional dashboard separately.

## Authorization and forwarding

The dashboard route requires one Authorization header. The caller supplies a local bearer and the upstream dashboard verifies it. The Gateway never injects the credential. Missing or invalid authorization returns 401. Only GET is mapped. Unexpected query parameters reach the dashboard, which rejects them with 400. Team Auth integration is pending. The existing proxy does not authenticate all traffic. Keep the lab on trusted loopback.

The proxy preserves method, body, query, eligible headers and upstream status. It strips hop-by-hop and untrusted forwarding metadata and supplies a request ID. CORS permits configured browser origins and includes Authorization and Idempotency-Key. Inventory writes still require a stable `orderId` in the body. See `TEAM-CONTRACT.md`.

Use `GATEWAY_ALLOWED_SERVICE_HOSTS` and `GATEWAY_CORS_ORIGINS` to restrict targets and browser origins. Service URLs must be HTTP(S) origins without credentials, extra paths, query or fragment. Forwarding and readiness timeouts default to 5 and 1 seconds respectively. Configure `GATEWAY_TIMEOUT_SECONDS` and `GATEWAY_READINESS_TIMEOUT_SECONDS`. The default `GATEWAY_MAX_REQUEST_BODY_BYTES` is 2097152. Oversized requests return 413. A refused upstream connection returns 503 and a timeout returns 504.

## Live smoke check

```powershell
Invoke-RestMethod http://127.0.0.1:58080/health
$token = Read-Host 'Local dashboard bearer' -MaskInput
Invoke-RestMethod http://127.0.0.1:58080/api/dashboard/inventory -Headers @{Authorization="Bearer $token"}
Remove-Variable token
```

The pytest suite uses simulated upstream transports for routing, CORS, errors and header checks. A passing suite does not prove availability of external services. The Inventory dashboard covers stock only.

## Alternate ports and shutdown

For the Inventory README example set INVENTORY_SERVICE_URL to http://127.0.0.1:58133 and INVENTORY_DASHBOARD_URL to http://127.0.0.1:58144 before launching Uvicorn. Use --port 58130 and update the smoke URLs accordingly. The dashboard route needs a configured origin and the caller's valid bearer. Keep the loopback binding. Stop new traffic and press Ctrl+C in the Gateway terminal before stopping upstreams. Wait for Uvicorn to finish.
