import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import billing
from app.services import system_billing_service as sb
from app.services.sqlite_service import SQLiteRestClient


class FakeAsaas:
    def __init__(self, p): self._p = p
    def list_payments(self, *, payment_date_ge=None, payment_date_le=None,
                      billing_type=None, status=None, offset=0, limit=100):
        return {"data": self._p, "totalCount": len(self._p), "hasMore": False}


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    c = SQLiteRestClient(db_path=str(tmp_path / "t.db"))
    monkeypatch.setattr(sb, "_client", lambda: c)
    monkeypatch.setattr(sb, "_asaas", lambda: FakeAsaas(
        [{"id": "pay_1", "value": 213.0, "status": "RECEIVED", "paymentDate": "2026-07-10"}]))
    monkeypatch.delenv("SYSTEM_BILLING_FEE_PER_QR", raising=False)
    app = FastAPI()

    # TEST-only: injeta request.state.role a partir do header x-mock-role.
    # Em prod o role vem do middleware de auth real (main.py) — o router
    # nunca lê headers diretamente (ver app/routers/billing.py:_role).
    @app.middleware("http")
    async def _inject_role(request, call_next):
        r = request.headers.get("x-mock-role")
        if r:
            request.state.role = r
        return await call_next(request)

    app.include_router(billing.router)
    return TestClient(app)


TEST = {"x-mock-role": "test"}


# --- acesso liberado para o role de homologação `test` ---

def test_get_month_returns_kpis(app_client):
    r = app_client.get("/api/dashboard/system-billing?month=2026-07", headers=TEST)
    assert r.status_code == 200
    body = r.json()
    assert body["qr_count"] == 1 and body["total_amount"] == 0.99


def test_export_csv(app_client):
    r = app_client.get("/api/dashboard/system-billing/export?month=2026-07", headers=TEST)
    assert r.status_code == 200
    assert "text/csv" in r.headers["content-type"]
    assert "pay_1" in r.text and "0.99" in r.text


def test_test_role_can_close(app_client):
    r = app_client.post("/api/dashboard/system-billing/close?month=2026-06", headers=TEST)
    assert r.status_code == 200
    assert r.json()["status"] == "closed"


# --- gate de homologação: só `test` acessa; demais levam 403 ---

@pytest.mark.parametrize("headers", [
    {},                              # sem role
    {"x-mock-role": "admin"},        # admin oficial NÃO vê homologação
    {"x-mock-role": "estoque"},
])
def test_non_test_roles_are_forbidden(app_client, headers):
    assert app_client.get("/api/dashboard/system-billing?month=2026-07", headers=headers).status_code == 403
    assert app_client.get("/api/dashboard/system-billing/export?month=2026-07", headers=headers).status_code == 403
    assert app_client.post("/api/dashboard/system-billing/close?month=2026-06", headers=headers).status_code == 403
