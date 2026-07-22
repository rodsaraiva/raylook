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
    enq = db.insert("enquetes", {"external_poll_id": "poll_1", "produto_id": prod["id"],
        "titulo": "Enquete", "status": "open"})[0]
    pacote = db.insert("pacotes", {"enquete_id": enq["id"], "sequence_no": 1,
        "status": "approved"})[0]
    venda = db.insert("vendas", {"pacote_id": pacote["id"], "cliente_id": cli["id"],
        "produto_id": prod["id"], "qty": 3, "unit_price": 71, "subtotal": 213,
        "total_amount": 213, "status": "approved"})[0]
    db.insert("pagamentos", {"venda_id": venda["id"], "provider": "asaas",
        "provider_payment_id": "pay_1", "status": "paid"})
    monkeypatch.setattr(sb, "_asaas", lambda: FakeAsaas([_pay("pay_1", 213.0)]))
    out = sb.get_month("2026-07")
    item = out["items"][0]
    assert item["cliente_nome"] == "Ana R."
    assert item["pedido_desc"] == "Vestido · 3 pç"


def _make_venda_parents(db):
    """FKs de vendas (pacote_id/cliente_id/produto_id) são reais no SQLite
    (PRAGMA foreign_keys=ON) — cria a cadeia mínima produtos→clientes→enquetes→pacotes."""
    prod = db.insert("produtos", {"nome": "Vestido", "valor_unitario": 71.0})[0]
    cli = db.insert("clientes", {"nome": "Cliente Teste", "celular": "5511999990000"})[0]
    enq = db.insert("enquetes", {"external_poll_id": f"poll_{cli['id']}",
        "produto_id": prod["id"], "titulo": "Enquete", "status": "open"})[0]
    pacote = db.insert("pacotes", {"enquete_id": enq["id"], "sequence_no": 1,
        "status": "approved"})[0]
    return pacote["id"], cli["id"], prod["id"]


def test_reconciliation_flags_paid_in_bank_not_in_asaas(db, monkeypatch):
    # banco diz paid com QR, mas o Asaas não devolve esse id como pago (caso SABRINA)
    pacote_id, cliente_id, produto_id = _make_venda_parents(db)
    venda = db.insert("vendas", {"pacote_id": pacote_id, "cliente_id": cliente_id,
        "produto_id": produto_id, "qty": 6, "unit_price": 71, "subtotal": 426,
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
    pacote_id, cliente_id, produto_id = _make_venda_parents(db)
    venda = db.insert("vendas", {"pacote_id": pacote_id, "cliente_id": cliente_id,
        "produto_id": produto_id, "qty": 3, "unit_price": 71, "subtotal": 213,
        "total_amount": 213, "status": "approved"})[0]
    db.insert("pagamentos", {"venda_id": venda["id"], "provider": "asaas",
        "provider_payment_id": "pay_ok", "status": "paid",
        "paid_at": "2026-07-10T10:00:00Z"})
    monkeypatch.setattr(sb, "_asaas", lambda: FakeAsaas([_pay("pay_ok", 213.0)]))
    rec = sb.get_month("2026-07")["reconciliation"]
    assert rec["paid_not_received"] == [] and rec["received_no_link"] == []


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
