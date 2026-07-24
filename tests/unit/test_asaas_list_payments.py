import integrations.asaas.client as client_mod
from integrations.asaas.client import AsaasClient
from integrations.asaas.rate_limiter import RateLimiter


class _FakeResp:
    ok = True; status_code = 200
    def __init__(self, body): self._body = body; self.text = "{}"
    def json(self): return self._body
    def raise_for_status(self): return None


def test_list_payments_builds_asaas_filters(monkeypatch):
    monkeypatch.setattr(client_mod, "_sandbox_enabled", lambda: False)
    monkeypatch.setattr(client_mod, "_LIMITER", RateLimiter(0.0))
    captured = {}
    def fake_request(method, url, **kw):
        captured["method"] = method; captured["url"] = url; captured["params"] = kw.get("params")
        return _FakeResp({"data": [{"id": "pay_1"}], "totalCount": 1, "hasMore": False})
    monkeypatch.setattr(client_mod.requests, "request", fake_request)

    c = AsaasClient(api_key="x", base_url="https://e/v3/")
    out = c.list_payments(payment_date_ge="2026-07-01", payment_date_le="2026-07-31",
                          billing_type="PIX", status="RECEIVED", offset=0, limit=100)

    assert out == {"data": [{"id": "pay_1"}], "totalCount": 1, "hasMore": False}
    assert captured["method"] == "GET"
    assert captured["url"].endswith("/payments")
    p = captured["params"]
    assert p["paymentDate[ge]"] == "2026-07-01" and p["paymentDate[le]"] == "2026-07-31"
    assert p["billingType"] == "PIX" and p["status"] == "RECEIVED"
    assert p["offset"] == 0 and p["limit"] == 100


def test_list_payments_sandbox_returns_empty(monkeypatch):
    monkeypatch.setattr(client_mod, "_sandbox_enabled", lambda: True)
    c = AsaasClient(api_key="x", base_url="https://e/v3/")
    out = c.list_payments(payment_date_ge="2026-07-01", billing_type="PIX")
    assert out == {"data": [], "totalCount": 0, "hasMore": False}


def test_post_payments_stub_not_shadowed_by_list_branch(monkeypatch):
    monkeypatch.setattr(client_mod, "_sandbox_enabled", lambda: True)
    c = AsaasClient(api_key="x", base_url="https://e/v3/")
    out = c._request("POST", "payments", json={"value": 10})
    assert "id" in out and out.get("status") == "PENDING"  # creation stub, not the list stub
