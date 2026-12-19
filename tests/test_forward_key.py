def test_inventory_idempotency_forwarding():
    import httpx
    from app.main import create_app
    from fastapi.testclient import TestClient
    seen=[]
    def upstream(request):
        seen.append(request.headers.get("idempotency-key"))
        return httpx.Response(200,json={})
    with TestClient(create_app(transport=httpx.MockTransport(upstream))) as client:
        client.post("/api/inventory/reserve",headers={"Idempotency-Key":"opaque"})
    assert seen==["opaque"]
