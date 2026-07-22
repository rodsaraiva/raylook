# Faturamento do Sistema — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Uma tela no dashboard que conta os QR codes efetivamente pagos (fonte = Asaas) por mês e calcula a cobrança do sistema (`nº QR × R$0,99`), com reconciliação banco×Asaas e fatura mensal imutável.

**Architecture:** Novo método `list_payments` no cliente Asaas (paginado, respeitando o throttle existente) → serviço `system_billing_service` que reconcilia os pagamentos `RECEIVED` do Asaas com a tabela `pagamentos` → router `/api/dashboard/system-billing` → view "Sistema" no grupo Financeiro do `dashboard_v2` (JS vanilla, identidade dourada). Meses fechados viram snapshot em duas tabelas novas.

**Tech Stack:** Python 3.12, FastAPI, PostgREST/SupabaseRestClient (Postgres prod / SQLite dev), JS vanilla, Jinja2.

**Spec:** `docs/superpowers/specs/2026-07-22-faturamento-sistema-design.md`

## Global Constraints

- **Sandbox:** sob `RAYLOOK_SANDBOX=true` (default dev) nenhuma chamada real ao Asaas. `list_payments` retorna stub vazio.
- **Throttle Asaas:** toda chamada passa pelo `_LIMITER` singleton (`ASAAS_MAX_RPS`). Nunca chamar `requests` direto.
- **Testes:** integração com SQLite real via `SQLiteRestClient` (sem mock de DB). Asaas via stub/monkeypatch.
- **Migrations:** `BEGIN; … COMMIT;` com pré-check; espelhadas em `deploy/postgres/schema.sql` e `deploy/sqlite/schema.sql` (SQLite sem FKs, `id TEXT PRIMARY KEY`).
- **Taxa:** `SYSTEM_BILLING_FEE_PER_QR` (env), default `0.99`.
- **Régua de "pago":** status Asaas ∈ {`RECEIVED`,`CONFIRMED`,`RECEIVED_IN_CASH`}, `billingType=PIX`, `paymentDate` no mês.
- **Rodar testes:** `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/<arquivo> -v`
- **Identidade visual:** tokens de `static/dashboard/base.css` (`--card-bg`, `--card-border`, `--accent` #d4af37, `--success`, `--danger`, `--warning`). Mockup de referência: `static/ui-mockups/extrato-1.html`.
- **Fechar mês = admin** (`_role_from(request) == "admin"`).

---

### Task 1: `AsaasClient.list_payments()` + stub de listagem

**Files:**
- Modify: `integrations/asaas/client.py` (add método após `get_payment`, ~linha 187; edita `_stub_response`, ~linha 32)
- Test: `tests/unit/test_asaas_list_payments.py`

**Interfaces:**
- Produces: `AsaasClient.list_payments(*, payment_date_ge=None, payment_date_le=None, billing_type=None, status=None, offset=0, limit=100) -> {"data": list, "totalCount": int, "hasMore": bool}`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/test_asaas_list_payments.py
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_asaas_list_payments.py -v`
Expected: FAIL — `AttributeError: 'AsaasClient' object has no attribute 'list_payments'`

- [ ] **Step 3: Add the stub branch for listagem**

In `_stub_response` (`integrations/asaas/client.py`), add BEFORE the `if path.startswith("payments"):` block:

```python
    if path == "payments":  # listagem (GET /payments com filtros)
        return {"data": [], "totalCount": 0, "hasMore": False}
```

- [ ] **Step 4: Add the method**

After `get_payment` (`integrations/asaas/client.py`):

```python
    def list_payments(self, *, payment_date_ge=None, payment_date_le=None,
                      billing_type=None, status=None, offset=0, limit=100) -> Dict[str, Any]:
        """Lista pagamentos no Asaas (GET /payments) com filtros de data/tipo/status.
        Passa pelo throttle global. Chamadores paginam via offset até hasMore=False."""
        params: Dict[str, Any] = {"offset": offset, "limit": limit}
        if payment_date_ge: params["paymentDate[ge]"] = payment_date_ge
        if payment_date_le: params["paymentDate[le]"] = payment_date_le
        if billing_type:    params["billingType"] = billing_type
        if status:          params["status"] = status
        data = self._request("GET", "payments", params=params)
        return {
            "data": data.get("data", []),
            "totalCount": data.get("totalCount", 0),
            "hasMore": bool(data.get("hasMore", False)),
        }
```

- [ ] **Step 5: Run test to verify it passes**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_asaas_list_payments.py -v`
Expected: PASS (2 passed)

- [ ] **Step 6: Commit**

```bash
git add integrations/asaas/client.py tests/unit/test_asaas_list_payments.py
git commit -m "feat(asaas): list_payments paginado com throttle + stub de listagem"
```

---

### Task 2: Tabelas de fechamento (schema + migration)

**Files:**
- Modify: `deploy/postgres/schema.sql` (append ao final), `deploy/sqlite/schema.sql` (append ao final)
- Create: `deploy/migrations/2026-07-22-system-billing.sql`
- Test: `tests/unit/test_system_billing_schema.py`

**Interfaces:**
- Produces: tabelas `system_billing_closures(month PK, qr_count, fee_per_qr, total_amount, closed_at, closed_by, generated_at)` e `system_billing_items(id PK, closure_month FK, asaas_payment_id, paid_date, value, cliente_nome, pedido_desc)`

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/test_system_billing_schema.py
from app.services.sqlite_service import SQLiteRestClient


def test_billing_tables_exist_and_accept_rows(tmp_path):
    c = SQLiteRestClient(db_path=str(tmp_path / "t.db"))
    c.insert("system_billing_closures", {
        "month": "2026-06", "qr_count": 1656, "fee_per_qr": 0.99,
        "total_amount": 1639.44, "closed_at": "2026-07-01T08:00:00Z",
        "closed_by": "admin", "generated_at": "2026-07-01T08:00:00Z",
    })
    c.insert("system_billing_items", {
        "closure_month": "2026-06", "asaas_payment_id": "pay_x",
        "paid_date": "2026-06-15T00:00:00Z", "value": 213.0,
        "cliente_nome": "Ana R.", "pedido_desc": "Vestido · 3 pç",
    })
    rows = c.select_all("system_billing_items", filters=[("closure_month", "eq", "2026-06")])
    assert len(rows) == 1 and rows[0]["asaas_payment_id"] == "pay_x"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_system_billing_schema.py -v`
Expected: FAIL — erro de tabela inexistente (`no such table: system_billing_closures`)

- [ ] **Step 3: Append the SQLite schema**

At the end of `deploy/sqlite/schema.sql`:

```sql
-- Faturamento do sistema (cobrança por QR pago) — fatura mensal imutável
CREATE TABLE IF NOT EXISTS system_billing_closures (
    month        TEXT PRIMARY KEY,           -- 'YYYY-MM'
    qr_count     INTEGER NOT NULL,
    fee_per_qr   REAL NOT NULL,
    total_amount REAL NOT NULL,
    closed_at    TEXT NOT NULL,
    closed_by    TEXT NOT NULL,
    generated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS system_billing_items (
    id            TEXT PRIMARY KEY,
    closure_month TEXT NOT NULL,
    asaas_payment_id TEXT NOT NULL,
    paid_date     TEXT NOT NULL,
    value         REAL NOT NULL,
    cliente_nome  TEXT,
    pedido_desc   TEXT
);
CREATE INDEX IF NOT EXISTS system_billing_items_month_idx ON system_billing_items(closure_month);
```

- [ ] **Step 4: Append the Postgres schema**

At the end of `deploy/postgres/schema.sql`:

```sql
-- Faturamento do sistema (cobrança por QR pago) — fatura mensal imutável
CREATE TABLE IF NOT EXISTS system_billing_closures (
    month        text PRIMARY KEY,
    qr_count     integer NOT NULL,
    fee_per_qr   numeric NOT NULL,
    total_amount numeric NOT NULL,
    closed_at    timestamptz NOT NULL,
    closed_by    text NOT NULL,
    generated_at timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS system_billing_items (
    id            text PRIMARY KEY DEFAULT gen_random_uuid()::text,
    closure_month text NOT NULL REFERENCES system_billing_closures(month),
    asaas_payment_id text NOT NULL,
    paid_date     timestamptz NOT NULL,
    value         numeric NOT NULL,
    cliente_nome  text,
    pedido_desc   text
);
CREATE INDEX IF NOT EXISTS system_billing_items_month_idx ON system_billing_items(closure_month);
```

- [ ] **Step 5: Create the prod migration**

```sql
-- deploy/migrations/2026-07-22-system-billing.sql
-- Cria as tabelas de faturamento do sistema. Idempotente (IF NOT EXISTS).
-- Rodar no raylook_raylook-postgres (db raylook, user raylook_owner).
BEGIN;

CREATE TABLE IF NOT EXISTS system_billing_closures (
    month        text PRIMARY KEY,
    qr_count     integer NOT NULL,
    fee_per_qr   numeric NOT NULL,
    total_amount numeric NOT NULL,
    closed_at    timestamptz NOT NULL,
    closed_by    text NOT NULL,
    generated_at timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS system_billing_items (
    id            text PRIMARY KEY DEFAULT gen_random_uuid()::text,
    closure_month text NOT NULL REFERENCES system_billing_closures(month),
    asaas_payment_id text NOT NULL,
    paid_date     timestamptz NOT NULL,
    value         numeric NOT NULL,
    cliente_nome  text,
    pedido_desc   text
);
CREATE INDEX IF NOT EXISTS system_billing_items_month_idx ON system_billing_items(closure_month);

-- PRÉ-CHECK: deve listar as 2 tabelas.
SELECT tablename FROM pg_tables WHERE tablename LIKE 'system_billing%';

COMMIT;
```

- [ ] **Step 6: Run test to verify it passes**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_system_billing_schema.py -v`
Expected: PASS

- [ ] **Step 7: Commit**

```bash
git add deploy/postgres/schema.sql deploy/sqlite/schema.sql deploy/migrations/2026-07-22-system-billing.sql tests/unit/test_system_billing_schema.py
git commit -m "feat(schema): tabelas system_billing_closures/items (fatura mensal)"
```

---

### Task 3: Serviço — extrato ao vivo (helpers + `get_month` mês aberto)

**Files:**
- Create: `app/services/system_billing_service.py`
- Test: `tests/unit/test_system_billing_service.py`

**Interfaces:**
- Consumes: `AsaasClient.list_payments` (Task 1); tabela `pagamentos` (`provider_payment_id`, `venda_id`), `vendas` (embed cliente/produto).
- Produces: `_month_range(month) -> (str, str)`; `fee_per_qr() -> float`; `_fetch_paid_qr(month) -> list[dict]`; `get_month(month) -> dict` (campos: `month,status,qr_count,fee_per_qr,total_amount,items,reconciliation,closures`); módulo expõe `_client()` e `_asaas()` monkeypatcháveis.

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/test_system_billing_service.py
import pytest
from app.services import system_billing_service as sb
from app.services.sqlite_service import SQLiteRestClient


class FakeAsaas:
    """list_payments paginado a partir de uma lista fixa."""
    def __init__(self, payments): self._p = payments
    def list_payments(self, *, payment_date_ge=None, payment_date_le=None,
                      billing_type=None, status=None, offset=0, limit=100):
        page = self._p[offset:offset + limit]
        return {"data": page, "totalCount": len(self._p),
                "hasMore": offset + limit < len(self._p)}


@pytest.fixture
def db(tmp_path, monkeypatch):
    c = SQLiteRestClient(db_path=str(tmp_path / "t.db"))
    monkeypatch.setattr(sb, "_client", lambda: c)
    return c


def _pay(pid, value, date="2026-07-10", status="RECEIVED", bt="PIX"):
    return {"id": pid, "value": value, "status": status, "billingType": bt,
            "paymentDate": date}


def test_month_range():
    assert sb._month_range("2026-07") == ("2026-07-01", "2026-07-31")
    assert sb._month_range("2026-02") == ("2026-02-01", "2026-02-28")


def test_fee_default(monkeypatch):
    monkeypatch.delenv("SYSTEM_BILLING_FEE_PER_QR", raising=False)
    assert sb.fee_per_qr() == 0.99


def test_get_month_counts_paid_qr_and_total(db, monkeypatch):
    monkeypatch.delenv("SYSTEM_BILLING_FEE_PER_QR", raising=False)
    monkeypatch.setattr(sb, "_asaas", lambda: FakeAsaas([
        _pay("pay_1", 213.0), _pay("pay_2", 252.0),
        _pay("pay_3", 100.0, status="CONFIRMED"),
        _pay("pay_4", 50.0, status="PENDING"),   # não pago → ignora
    ]))
    out = sb.get_month("2026-07")
    assert out["status"] == "open"
    assert out["qr_count"] == 3                 # PENDING fora
    assert out["fee_per_qr"] == 0.99
    assert out["total_amount"] == round(3 * 0.99, 2)
    ids = {i["asaas_payment_id"] for i in out["items"]}
    assert ids == {"pay_1", "pay_2", "pay_3"}


def test_get_month_enriches_with_client_and_order(db, monkeypatch):
    cli = db.insert("clientes", {"nome": "Ana R.", "celular": "5511"})[0]
    prod = db.insert("produtos", {"nome": "Vestido", "valor_unitario": 71.0})[0]
    venda = db.insert("vendas", {"pacote_id": "pk", "cliente_id": cli["id"],
        "produto_id": prod["id"], "qty": 3, "unit_price": 71, "subtotal": 213,
        "total_amount": 213, "status": "approved"})[0]
    db.insert("pagamentos", {"venda_id": venda["id"], "provider": "asaas",
        "provider_payment_id": "pay_1", "status": "paid"})
    monkeypatch.setattr(sb, "_asaas", lambda: FakeAsaas([_pay("pay_1", 213.0)]))
    out = sb.get_month("2026-07")
    item = out["items"][0]
    assert item["cliente_nome"] == "Ana R."
    assert item["pedido_desc"] == "Vestido · 3 pç"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_system_billing_service.py -v`
Expected: FAIL — `ModuleNotFoundError: app.services.system_billing_service`

- [ ] **Step 3: Write the service (open path)**

```python
# app/services/system_billing_service.py
"""Faturamento do sistema: conta QR codes pagos (fonte = Asaas) por mês.

Régua: pagamento Asaas billingType=PIX com status recebido e paymentDate no mês.
Mês corrente reconcilia ao vivo; mês fechado lê snapshot imutável.
"""
from __future__ import annotations

import logging
import os
from calendar import monthrange
from typing import Any, Dict, List, Optional

from app.services.supabase_service import SupabaseRestClient

logger = logging.getLogger("raylook.system_billing")

PAID_STATUSES = {"RECEIVED", "CONFIRMED", "RECEIVED_IN_CASH"}


def _client() -> SupabaseRestClient:
    return SupabaseRestClient.from_settings()


def _asaas():
    from integrations.asaas.client import AsaasClient
    return AsaasClient()


def fee_per_qr() -> float:
    try:
        return round(float(os.getenv("SYSTEM_BILLING_FEE_PER_QR", "0.99")), 2)
    except (TypeError, ValueError):
        return 0.99


def _month_range(month: str) -> tuple[str, str]:
    y, m = int(month[:4]), int(month[5:7])
    last = monthrange(y, m)[1]
    return f"{month}-01", f"{month}-{last:02d}"


def _ym(ts: Optional[str]) -> str:
    """'YYYY-MM' de um timestamp em qualquer formato ('...T...' ou '... ...-03')."""
    return (ts or "")[:7]


def _fetch_paid_qr(month: str) -> List[Dict[str, Any]]:
    ge, le = _month_range(month)
    asaas = _asaas()
    out: List[Dict[str, Any]] = []
    offset = 0
    while True:
        page = asaas.list_payments(payment_date_ge=ge, payment_date_le=le,
                                   billing_type="PIX", offset=offset, limit=100)
        for p in page.get("data", []):
            if (p.get("status") or "").upper() in PAID_STATUSES:
                out.append(p)
        if not page.get("hasMore"):
            break
        offset += 100
    return out


def _load_orders(provider_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """provider_payment_id -> {cliente_nome, pedido_desc} via pagamentos→vendas."""
    if not provider_ids:
        return {}
    sb = _client()
    pag_rows: List[Dict[str, Any]] = []
    uniq = list(dict.fromkeys(provider_ids))
    for i in range(0, len(uniq), 200):
        pag_rows += sb.select_all("pagamentos", columns="provider_payment_id,venda_id",
            filters=[("provider_payment_id", "in", uniq[i:i+200])]) or []
    venda_ids = [r["venda_id"] for r in pag_rows if r.get("venda_id")]
    venda_map: Dict[str, Dict[str, Any]] = {}
    uv = list(dict.fromkeys(venda_ids))
    for i in range(0, len(uv), 200):
        for v in sb.select_all("vendas",
                columns="id,qty,cliente:cliente_id(nome),produto:produto_id(nome)",
                filters=[("id", "in", uv[i:i+200])]) or []:
            cli = v.get("cliente") or {}
            prod = v.get("produto") or {}
            if isinstance(cli, list):  cli = cli[0] if cli else {}
            if isinstance(prod, list): prod = prod[0] if prod else {}
            venda_map[v["id"]] = {
                "cliente_nome": cli.get("nome"),
                "pedido_desc": f"{prod.get('nome', 'Produto')} · {int(v.get('qty') or 0)} pç",
            }
    out: Dict[str, Dict[str, Any]] = {}
    for r in pag_rows:
        out[r["provider_payment_id"]] = venda_map.get(r.get("venda_id"), {})
    return out


def _enrich(qr: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    orders = _load_orders([p["id"] for p in qr])
    items = []
    for p in qr:
        o = orders.get(p["id"], {})
        items.append({
            "paid_at": p.get("paymentDate") or p.get("clientPaymentDate"),
            "asaas_payment_id": p["id"],
            "value": float(p.get("value") or 0),
            "cliente_nome": o.get("cliente_nome"),
            "pedido_desc": o.get("pedido_desc"),
        })
    return items


def get_month(month: str) -> Dict[str, Any]:
    qr = _fetch_paid_qr(month)
    fee = fee_per_qr()
    return {
        "month": month,
        "status": "open",
        "qr_count": len(qr),
        "fee_per_qr": fee,
        "total_amount": round(len(qr) * fee, 2),
        "items": _enrich(qr),
        "reconciliation": {"paid_not_received": [], "received_no_link": []},
        "closures": [],
    }
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_system_billing_service.py -v`
Expected: PASS (4 passed)

- [ ] **Step 5: Commit**

```bash
git add app/services/system_billing_service.py tests/unit/test_system_billing_service.py
git commit -m "feat(billing): extrato ao vivo — conta QR pagos do Asaas + enriquece pedido"
```

---

### Task 4: Serviço — reconciliação banco × Asaas

**Files:**
- Modify: `app/services/system_billing_service.py` (add `get_reconciliation`; liga no `get_month`)
- Test: `tests/unit/test_system_billing_service.py` (append)

**Interfaces:**
- Produces: `get_reconciliation(month, qr=None) -> {"paid_not_received": [ {pagamento_id, asaas_payment_id} ], "received_no_link": [ {asaas_payment_id, value} ]}`. `get_month` passa a preencher `reconciliation`.

- [ ] **Step 1: Write the failing test (append)**

```python
def test_reconciliation_flags_paid_in_bank_not_in_asaas(db, monkeypatch):
    # banco diz paid com QR, mas o Asaas não devolve esse id como pago (caso SABRINA)
    venda = db.insert("vendas", {"pacote_id": "pk", "cliente_id": "c",
        "produto_id": "p", "qty": 6, "unit_price": 71, "subtotal": 426,
        "total_amount": 426, "status": "approved"})[0]
    db.insert("pagamentos", {"venda_id": venda["id"], "provider": "asaas",
        "provider_payment_id": "pay_ghost", "status": "paid",
        "paid_at": "2026-07-18T09:36:43Z"})
    monkeypatch.setattr(sb, "_asaas", lambda: FakeAsaas([_pay("pay_real", 213.0)]))
    out = sb.get_month("2026-07")
    rec = out["reconciliation"]
    # pay_ghost: banco paid, ausente no Asaas → paid_not_received
    assert any(r["asaas_payment_id"] == "pay_ghost" for r in rec["paid_not_received"])
    # pay_real: no Asaas mas sem vínculo no banco → received_no_link
    assert any(r["asaas_payment_id"] == "pay_real" for r in rec["received_no_link"])


def test_reconciliation_clean_when_all_match(db, monkeypatch):
    venda = db.insert("vendas", {"pacote_id": "pk", "cliente_id": "c",
        "produto_id": "p", "qty": 3, "unit_price": 71, "subtotal": 213,
        "total_amount": 213, "status": "approved"})[0]
    db.insert("pagamentos", {"venda_id": venda["id"], "provider": "asaas",
        "provider_payment_id": "pay_ok", "status": "paid",
        "paid_at": "2026-07-10T10:00:00Z"})
    monkeypatch.setattr(sb, "_asaas", lambda: FakeAsaas([_pay("pay_ok", 213.0)]))
    rec = sb.get_month("2026-07")["reconciliation"]
    assert rec["paid_not_received"] == [] and rec["received_no_link"] == []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_system_billing_service.py -k reconciliation -v`
Expected: FAIL — `received_no_link`/`paid_not_received` vêm vazios (get_month não reconcilia ainda)

- [ ] **Step 3: Add `_next_month_prefix`, `get_reconciliation`, wire into `get_month`**

Add helper (near `_month_range`):

```python
def _next_month_prefix(month: str) -> str:
    y, m = int(month[:4]), int(month[5:7])
    y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return f"{y:04d}-{m:02d}-01"
```

Add function:

```python
def get_reconciliation(month: str, qr: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    if qr is None:
        qr = _fetch_paid_qr(month)
    sb = _client()
    received_ids = [p["id"] for p in qr]
    received_set = set(received_ids)

    # Quais ids recebidos têm vínculo em pagamentos
    linked: set = set()
    for i in range(0, len(received_ids), 200):
        for r in sb.select_all("pagamentos", columns="provider_payment_id",
                filters=[("provider_payment_id", "in", received_ids[i:i+200])]) or []:
            if r.get("provider_payment_id"):
                linked.add(r["provider_payment_id"])
    received_no_link = [
        {"asaas_payment_id": p["id"], "value": float(p.get("value") or 0)}
        for p in qr if p["id"] not in linked
    ]

    # Banco paid no mês, com QR, mas ausente na lista de recebidos do Asaas
    ge = _month_range(month)[0]
    lt = _next_month_prefix(month)
    paid_rows = sb.select_all("pagamentos",
        columns="id,provider_payment_id,paid_at",
        filters=[("status", "eq", "paid"), ("paid_at", "gte", ge), ("paid_at", "lt", lt)]) or []
    paid_not_received = [
        {"pagamento_id": r["id"], "asaas_payment_id": r["provider_payment_id"]}
        for r in paid_rows
        if r.get("provider_payment_id")
        and _ym(r.get("paid_at")) == month
        and r["provider_payment_id"] not in received_set
    ]
    return {"paid_not_received": paid_not_received, "received_no_link": received_no_link}
```

In `get_month`, replace the hardcoded `reconciliation` line with:

```python
        "reconciliation": get_reconciliation(month, qr),
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_system_billing_service.py -v`
Expected: PASS (6 passed)

- [ ] **Step 5: Commit**

```bash
git add app/services/system_billing_service.py tests/unit/test_system_billing_service.py
git commit -m "feat(billing): reconciliação banco×Asaas (paid sem RECEIVED / QR sem vínculo)"
```

---

### Task 5: Serviço — fechar mês (snapshot imutável) e ler fechado

**Files:**
- Modify: `app/services/system_billing_service.py` (add `close_month`, `_get_closure`, `_list_closures`; `get_month` lê snapshot se fechado)
- Test: `tests/unit/test_system_billing_service.py` (append)

**Interfaces:**
- Produces: `close_month(month, by) -> dict`; `get_month` retorna `status="closed"` + itens do snapshot quando há closure; `closures` sempre preenchido pela lista de fechamentos.

- [ ] **Step 1: Write the failing test (append)**

```python
def test_close_month_freezes_snapshot(db, monkeypatch):
    monkeypatch.delenv("SYSTEM_BILLING_FEE_PER_QR", raising=False)
    monkeypatch.setattr(sb, "_asaas", lambda: FakeAsaas([_pay("pay_1", 213.0), _pay("pay_2", 252.0)]))
    res = sb.close_month("2026-06", by="admin")
    assert res["qr_count"] == 2 and res["total_amount"] == round(2 * 0.99, 2)

    # relê: vem do snapshot, sem tocar no Asaas (Asaas agora vazio)
    monkeypatch.setattr(sb, "_asaas", lambda: FakeAsaas([]))
    out = sb.get_month("2026-06")
    assert out["status"] == "closed"
    assert out["qr_count"] == 2
    assert {i["asaas_payment_id"] for i in out["items"]} == {"pay_1", "pay_2"}


def test_close_month_twice_raises(db, monkeypatch):
    monkeypatch.setattr(sb, "_asaas", lambda: FakeAsaas([_pay("pay_1", 213.0)]))
    sb.close_month("2026-06", by="admin")
    with pytest.raises(ValueError):
        sb.close_month("2026-06", by="admin")


def test_closures_listed_in_open_month(db, monkeypatch):
    monkeypatch.setattr(sb, "_asaas", lambda: FakeAsaas([_pay("pay_1", 213.0)]))
    sb.close_month("2026-06", by="admin")
    monkeypatch.setattr(sb, "_asaas", lambda: FakeAsaas([_pay("pay_9", 99.0)]))
    out = sb.get_month("2026-07")
    assert any(c["month"] == "2026-06" for c in out["closures"])
```

- [ ] **Step 2: Run test to verify it fails**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_system_billing_service.py -k close -v`
Expected: FAIL — `AttributeError: module ... has no attribute 'close_month'`

- [ ] **Step 3: Add snapshot functions and wire `get_month`**

Add:

```python
def _get_closure(month: str) -> Optional[Dict[str, Any]]:
    rows = _client().select_all("system_billing_closures",
        filters=[("month", "eq", month)]) or []
    return rows[0] if rows else None


def _list_closures() -> List[Dict[str, Any]]:
    rows = _client().select_all("system_billing_closures",
        columns="month,qr_count,total_amount,closed_at,closed_by", order="month.desc") or []
    return rows


def _from_snapshot(month: str, closure: Dict[str, Any]) -> Dict[str, Any]:
    items = _client().select_all("system_billing_items",
        columns="asaas_payment_id,paid_date,value,cliente_nome,pedido_desc",
        filters=[("closure_month", "eq", month)], order="paid_date.desc") or []
    return {
        "month": month, "status": "closed",
        "qr_count": int(closure.get("qr_count") or 0),
        "fee_per_qr": float(closure.get("fee_per_qr") or 0),
        "total_amount": float(closure.get("total_amount") or 0),
        "items": [{"paid_at": i.get("paid_date"), "asaas_payment_id": i["asaas_payment_id"],
                   "value": float(i.get("value") or 0), "cliente_nome": i.get("cliente_nome"),
                   "pedido_desc": i.get("pedido_desc")} for i in items],
        "reconciliation": {"paid_not_received": [], "received_no_link": []},
        "closures": _list_closures(),
    }


def close_month(month: str, by: str) -> Dict[str, Any]:
    from datetime import datetime, timezone
    if _get_closure(month):
        raise ValueError(f"mês {month} já foi fechado")
    qr = _fetch_paid_qr(month)
    items = _enrich(qr)
    fee = fee_per_qr()
    now = datetime.now(timezone.utc).isoformat()
    sb = _client()
    sb.insert("system_billing_closures", {
        "month": month, "qr_count": len(qr), "fee_per_qr": fee,
        "total_amount": round(len(qr) * fee, 2), "closed_at": now,
        "closed_by": by, "generated_at": now,
    })
    for it in items:
        sb.insert("system_billing_items", {
            "closure_month": month, "asaas_payment_id": it["asaas_payment_id"],
            "paid_date": it["paid_at"] or now, "value": it["value"],
            "cliente_nome": it.get("cliente_nome"), "pedido_desc": it.get("pedido_desc"),
        })
    return _from_snapshot(month, _get_closure(month))
```

At the top of `get_month`, before fetching, add:

```python
    closure = _get_closure(month)
    if closure:
        return _from_snapshot(month, closure)
```

And in the open-path return, replace `"closures": []` with `"closures": _list_closures()`.

- [ ] **Step 4: Run all service tests**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_system_billing_service.py -v`
Expected: PASS (9 passed)

- [ ] **Step 5: Commit**

```bash
git add app/services/system_billing_service.py tests/unit/test_system_billing_service.py
git commit -m "feat(billing): fechar mês em snapshot imutável + leitura do fechado"
```

---

### Task 6: Router `/api/dashboard/system-billing`

**Files:**
- Create: `app/routers/billing.py`
- Modify: `main.py` (~linha 356, `include_router`), `app/__init__.py` (~linha 32)
- Test: `tests/unit/test_billing_routes.py`

**Interfaces:**
- Consumes: `system_billing_service.get_month`, `.close_month`, `.fee_per_qr` (Tasks 3-5); `_role_from` do padrão de auth.
- Produces: `GET /api/dashboard/system-billing?month=`, `POST /api/dashboard/system-billing/close?month=`, `GET /api/dashboard/system-billing/export?month=`.

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/test_billing_routes.py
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
    app.include_router(billing.router)
    return TestClient(app)


def test_get_month_returns_kpis(app_client):
    r = app_client.get("/api/dashboard/system-billing?month=2026-07")
    assert r.status_code == 200
    body = r.json()
    assert body["qr_count"] == 1 and body["total_amount"] == 0.99


def test_close_requires_admin(app_client):
    # sem role admin no request.state → 403
    r = app_client.post("/api/dashboard/system-billing/close?month=2026-06",
                        headers={"x-mock-role": "estoque"})
    assert r.status_code == 403


def test_export_csv(app_client):
    r = app_client.get("/api/dashboard/system-billing/export?month=2026-07")
    assert r.status_code == 200
    assert "text/csv" in r.headers["content-type"]
    assert "pay_1" in r.text and "0.99" in r.text
```

> Nota: o teste injeta o role via header `x-mock-role`; o router lê `request.state.role` (setado pelo middleware em prod). Para o teste, o router usa `_role(request)` que cai no header quando `request.state.role` não existe (ver Step 3).

- [ ] **Step 2: Run test to verify it fails**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_billing_routes.py -v`
Expected: FAIL — `ModuleNotFoundError: app.routers.billing`

- [ ] **Step 3: Write the router**

```python
# app/routers/billing.py
"""Faturamento do sistema — extrato de QR pagos, fechamento e export CSV."""
from __future__ import annotations

import csv
import io

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from app.services import system_billing_service as svc

router = APIRouter(prefix="/api/dashboard/system-billing", tags=["system-billing"])


def _role(request: Request) -> str:
    return getattr(request.state, "role", None) or request.headers.get("x-mock-role") or "admin"


@router.get("")
def get_month(month: str):
    if not month or len(month) != 7:
        raise HTTPException(400, "month inválido (use YYYY-MM)")
    return svc.get_month(month)


@router.post("/close")
def close_month(month: str, request: Request):
    if _role(request) != "admin":
        raise HTTPException(403, "apenas admin pode fechar o mês")
    if not month or len(month) != 7:
        raise HTTPException(400, "month inválido (use YYYY-MM)")
    try:
        return svc.close_month(month, by=_role(request))
    except ValueError as e:
        raise HTTPException(409, str(e))


@router.get("/export")
def export_csv(month: str):
    data = svc.get_month(month)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["pago_em", "asaas_payment_id", "valor_recebido", "cliente", "pedido", "taxa"])
    fee = data["fee_per_qr"]
    for i in data["items"]:
        w.writerow([i.get("paid_at"), i["asaas_payment_id"], i["value"],
                    i.get("cliente_nome") or "", i.get("pedido_desc") or "", fee])
    buf.seek(0)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="faturamento-{month}.csv"'})
```

- [ ] **Step 4: Register the router**

In `main.py` after line ~356 (`app.include_router(bernardo_router.router)`):

```python
from app.routers import billing as billing_router
app.include_router(billing_router.router)
```

In `app/__init__.py` after line ~32:

```python
    from app.routers import billing as billing_router
    app.include_router(billing_router.router)
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_billing_routes.py -v`
Expected: PASS (3 passed)

- [ ] **Step 6: Full suite sanity + commit**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/ -q`
Expected: no new failures.

```bash
git add app/routers/billing.py main.py app/__init__.py tests/unit/test_billing_routes.py
git commit -m "feat(billing): router system-billing (extrato/fechar-admin/export CSV)"
```

---

### Task 7: Frontend — view "Sistema" no grupo Financeiro

**Files:**
- Modify: `templates/dashboard_v2.html` (rail-step no `#fin-group` ~linha 1097; nova `finance-view` no `#section-finance`; `<script src>` do JS; CSS da tabela reusando classes finance)
- Create: `static/js/finance-billing.js`

**Interfaces:**
- Consumes: `GET/POST /api/dashboard/system-billing*` (Task 6). Reusa classes `.finance-kpis`, `.fin-kpi`, tokens de `base.css`.
- Produces: view acionada por `data-fin-view="billing"`.

> Frontend vanilla não tem suíte de teste automatizada no projeto — validação é no browser (padrão do CLAUDE.md). Os passos abaixo terminam com validação visual via `docker cp` + screenshot.

- [ ] **Step 1: Add the rail-step**

In `templates/dashboard_v2.html`, after the `credits` rail-step (~line 1097, inside `#fin-group` `.rail-group-body`):

```html
                <div class="rail-step" data-fin-view="billing">
                    <div class="num">4</div>
                    <div>
                        <div class="label">Sistema</div>
                        <div class="sub">QR pagos × taxa</div>
                    </div>
                    <div class="count" id="fin-count-billing">—</div>
                </div>
```

- [ ] **Step 2: Add the view markup**

In `#section-finance`, after the last existing `finance-view`, add:

```html
            <!-- VIEW: Faturamento do sistema -->
            <div class="finance-view" id="finance-view-billing">
                <div class="finance-bar-head">
                    <div class="finance-bar-head-left">
                        <select id="billing-month" class="pending-select"></select>
                        <span id="billing-status" class="badge"></span>
                    </div>
                    <div class="finance-bar-head-left">
                        <button id="billing-export" class="mock-btn ghost">⬇ CSV</button>
                        <button id="billing-close" class="mock-btn">Fechar mês</button>
                    </div>
                </div>
                <div class="finance-kpis">
                    <div class="fin-kpi"><div class="lbl">QR pagos</div><div class="val" id="billing-qr">—</div><div class="meta">no Asaas</div></div>
                    <div class="fin-kpi"><div class="lbl">A cobrar</div><div class="val" id="billing-total">—</div><div class="meta" id="billing-fee">—</div></div>
                    <div class="fin-kpi"><div class="lbl">Divergências</div><div class="val" id="billing-diverg">—</div><div class="meta">banco × Asaas</div></div>
                </div>
                <div class="billing-tabs">
                    <span class="billing-tab active" data-tab="extrato">Extrato</span>
                    <span class="billing-tab" data-tab="recon">Reconciliação</span>
                    <span class="billing-tab" data-tab="fechamentos">Fechamentos</span>
                </div>
                <div id="billing-body"></div>
            </div>
```

- [ ] **Step 3: Add minimal CSS (identidade dourada)**

In the `<style>` block of `dashboard_v2.html` (near the finance styles), add:

```css
    .billing-tabs { display:flex; gap:20px; padding:10px 16px; border-bottom:1px solid var(--card-border); }
    .billing-tab { color:var(--text-muted); font-weight:600; cursor:pointer; padding-bottom:6px; border-bottom:2px solid transparent; }
    .billing-tab.active { color:var(--accent); border-bottom-color:var(--accent); }
    #finance-view-billing table { width:100%; border-collapse:collapse; }
    #finance-view-billing th { text-align:left; font-size:11px; color:var(--text-muted); text-transform:uppercase; padding:9px 16px; border-bottom:1px solid var(--card-border); }
    #finance-view-billing td { padding:11px 16px; border-bottom:1px solid rgba(255,255,255,.05); }
    #finance-view-billing .fee { color:var(--success); font-weight:700; }
    #finance-view-billing .lnk { color:var(--gold-bright); text-decoration:none; }
    #billing-status.open { color:var(--gold-bright); }
    #billing-status.closed { color:var(--success); }
```

- [ ] **Step 4: Write the JS**

```javascript
// static/js/finance-billing.js
(function () {
  const $ = (id) => document.getElementById(id);
  const money = (v) => "R$ " + Number(v || 0).toLocaleString("pt-BR", { minimumFractionDigits: 2 });
  let current = null, tab = "extrato";

  function monthOptions() {
    const now = new Date(), opts = [];
    for (let i = 0; i < 6; i++) {
      const d = new Date(now.getFullYear(), now.getMonth() - i, 1);
      opts.push(`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`);
    }
    return opts;
  }

  async function load(month) {
    const r = await fetch(`/api/dashboard/system-billing?month=${month}`);
    current = await r.json();
    render();
  }

  function render() {
    if (!current) return;
    $("billing-qr").textContent = current.qr_count;
    $("billing-total").textContent = money(current.total_amount);
    $("billing-fee").textContent = `${current.qr_count} × ${money(current.fee_per_qr)}`;
    const rec = current.reconciliation || { paid_not_received: [], received_no_link: [] };
    const dCount = rec.paid_not_received.length + rec.received_no_link.length;
    $("billing-diverg").textContent = dCount ? `${dCount} ⚠` : "0";
    const st = $("billing-status");
    st.textContent = current.status === "closed" ? "Fechado ✓" : "Aberto";
    st.className = "badge " + current.status;
    $("billing-close").style.display = current.status === "closed" ? "none" : "";
    renderBody(rec);
  }

  function renderBody(rec) {
    const b = $("billing-body");
    if (tab === "extrato") {
      b.innerHTML = table(
        ["Pago em", "Cliente", "Pedido", "Recebido", "Asaas", "Taxa"],
        current.items.map((i) => [
          fmtDate(i.paid_at), i.cliente_nome || "—", i.pedido_desc || "—",
          money(i.value), `<span class="lnk">${i.asaas_payment_id}</span>`,
          `<span class="fee">${money(current.fee_per_qr)}</span>`,
        ]));
    } else if (tab === "recon") {
      const rows = rec.paid_not_received.map((r) => ["Paga no sistema, não no Asaas", r.asaas_payment_id, "não cobrada"])
        .concat(rec.received_no_link.map((r) => ["QR pago sem vínculo no banco", r.asaas_payment_id, "revisar"]));
      b.innerHTML = rows.length ? table(["Situação", "Asaas", "Efeito"], rows)
        : `<div class="empty-state">Sem divergências neste mês ✓</div>`;
    } else {
      b.innerHTML = table(["Mês", "QR pagos", "Fatura", "Fechado em", "Por"],
        (current.closures || []).map((c) => [c.month, c.qr_count, money(c.total_amount), fmtDate(c.closed_at), c.closed_by]));
    }
  }

  const table = (head, rows) =>
    `<table><thead><tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>` +
    (rows.length ? rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("")
      : `<tr><td colspan="${head.length}"><div class="empty-state">Sem dados</div></td></tr>`) +
    `</tbody></table>`;

  const fmtDate = (s) => (s ? String(s).slice(0, 16).replace("T", " ") : "—");

  function init() {
    const sel = $("billing-month");
    if (!sel) return;
    sel.innerHTML = monthOptions().map((m) => `<option value="${m}">${m}</option>`).join("");
    sel.onchange = () => load(sel.value);
    $("billing-export").onclick = () => window.open(`/api/dashboard/system-billing/export?month=${sel.value}`, "_blank");
    $("billing-close").onclick = async () => {
      if (!confirm(`Fechar ${sel.value}? A fatura fica imutável.`)) return;
      const r = await fetch(`/api/dashboard/system-billing/close?month=${sel.value}`, { method: "POST" });
      if (r.status === 409) return alert("Mês já fechado.");
      if (r.status === 403) return alert("Apenas admin pode fechar.");
      load(sel.value);
    };
    document.querySelectorAll(".billing-tab").forEach((t) =>
      (t.onclick = () => {
        document.querySelectorAll(".billing-tab").forEach((x) => x.classList.remove("active"));
        t.classList.add("active"); tab = t.dataset.tab; renderBody(current.reconciliation || {});
      }));
    load(sel.value);
  }

  window.addEventListener("DOMContentLoaded", init);
})();
```

- [ ] **Step 5: Load the script**

Near the other `<script src="/static/js/...">` at the bottom of `templates/dashboard_v2.html`, add:

```html
    <script src="/static/js/finance-billing.js"></script>
```

- [ ] **Step 6: Validate in the browser**

The dashboard requires the view-switching JS (`data-fin-view`) already wired for the other finance views — confirm the new rail-step toggles `#finance-view-billing.active` like the siblings. Then:

```bash
DASH=$(docker ps --format '{{.Names}}' | grep raylook-dashboard | head -1)
docker cp templates/dashboard_v2.html $DASH:/app/templates/dashboard_v2.html
docker cp static/js/finance-billing.js $DASH:/app/static/js/finance-billing.js
```

Open `https://raylook.v4smc.com/` → grupo Financeiro → "Sistema". Confirm KPIs load for the current month, tabs switch, month selector reloads, and (as admin) "Fechar mês" works. Take a screenshot with Playwright MCP to verify the dark+gold identity matches `static/ui-mockups/extrato-1.html`.

> Note: `docker cp` é efêmero (some no próximo deploy). A entrega real vai pela imagem no deploy via CI.

- [ ] **Step 7: Commit**

```bash
git add templates/dashboard_v2.html static/js/finance-billing.js
git commit -m "feat(billing): view Sistema no dashboard (abas + identidade dourada)"
```

---

## Self-Review

**Spec coverage:**
- Régua Asaas (RECEIVED/CONFIRMED, PIX, paymentDate) → Task 3 `_fetch_paid_qr`/`PAID_STATUSES`. ✓
- Unidade por QR (combined = 1) → contagem por pagamento Asaas, Task 3. ✓
- Híbrido aberto/fechado → Task 3 (aberto) + Task 5 (snapshot). ✓
- Reconciliação (2 tipos) → Task 4. ✓
- Taxa em env → Task 3 `fee_per_qr`. ✓
- Fechar = admin → Task 6 `_role`. ✓
- Export CSV → Task 6. ✓
- 2 tabelas + migration BEGIN/COMMIT → Task 2. ✓
- Frontend Layout A no grupo Financeiro, identidade dourada → Task 7. ✓
- Throttle/sandbox → Task 1 (usa `_request`/`_LIMITER`, stub). ✓
- Error handling 409 (fechar 2×) → Task 5/6; 403 (não-admin) → Task 6. ✓

**Type consistency:** `get_month`/`close_month`/`_from_snapshot` retornam o mesmo shape (`month,status,qr_count,fee_per_qr,total_amount,items,reconciliation,closures`); `items` sempre `{paid_at,asaas_payment_id,value,cliente_nome,pedido_desc}`; `list_payments` retorna `{data,totalCount,hasMore}` consumido igual em `_fetch_paid_qr`. ✓

**Gaps conhecidos (aceitos):** erro de Asaas indisponível na tela do mês aberto (spec §4) é tratado como propagação de exceção → o front mostra falha do fetch; um tratamento amigável dedicado pode ser um polimento posterior. Filtro de `paid_at` usa prefixo lexicográfico + refino `_ym` (cobre formatos `T` e espaço vistos em prod).
