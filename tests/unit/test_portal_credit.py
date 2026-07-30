"""Testes do abate de crédito na geração de PIX combinado (portal).

credit_service roda contra SQLite REAL (pega erros de chave/ledger);
Asaas e get_client_orders ficam mockados.
"""
import pytest

from app.services import portal_service as ps
from app.services import credit_service as cs
from app.services.sqlite_service import SQLiteRestClient


class FakeAsaas:
    def __init__(self):
        self.created = []
    def create_customer(self, name, phone, cpf_cnpj):
        return {"id": "cus_1"}
    def create_payment_pix(self, customer_id, amount, due, description):
        self.created.append(amount)
        return {"id": "pay_1", "invoiceUrl": "http://x"}
    def get_payment_pix_with_retry(self, pid):
        return {"pix_payload": "PIXPAYLOAD", "paymentLink": "http://link"}


class _FakeSb:
    """Cobre só os acessos que create_combined_pix faz fora do credit_service:
    select de clientes (cpf) e o update de pagamentos (via _mark_paid_with_credit)."""
    def __init__(self):
        self.paid = []
    def select(self, table, columns=None, filters=None, limit=None):
        if table == "clientes":
            return [{"nome": "Ana", "celular": "5511999", "cpf_cnpj": "12345678900"}]
        return []
    def update(self, table, payload, filters=None):
        if table == "pagamentos" and payload.get("status") == "paid":
            pid = dict((f[0], f[2]) for f in (filters or [])).get("id")
            self.paid.append(pid)
        return []
    def select_all(self, table, columns=None, filters=None, order=None):
        return []


@pytest.fixture
def env(tmp_path, monkeypatch):
    # credit_service usa SQLite real; portal usa _FakeSb pros demais acessos
    real = SQLiteRestClient(db_path=str(tmp_path / "test.db"))
    real.insert("clientes", {"id": "C1", "nome": "Ana", "celular": "5511999"})
    monkeypatch.setattr(cs, "_client", lambda: real)

    fake = _FakeSb()
    monkeypatch.setattr(ps, "_client", lambda: fake)

    asaas = FakeAsaas()
    monkeypatch.setattr("integrations.asaas.client.AsaasClient", lambda: asaas)

    monkeypatch.setattr("app.services.runtime_state_service.runtime_state_enabled", lambda: False)
    return asaas, fake, real


def _orders(*amounts):
    return [
        {"status": "pending", "pagamento_id": f"P{i}", "total_amount": a}
        for i, a in enumerate(amounts)
    ]


def test_combined_partial_credit(env, monkeypatch):
    asaas, fake, real = env
    cs.add_credit("C1", 50.0, descricao="seed")
    monkeypatch.setattr(ps, "get_client_orders", lambda cid: _orders(120.0, 80.0))
    calls = []
    monkeypatch.setattr(ps, "_supersede_overlapping_charges",
                        lambda cid, order_ids, **kw: calls.append((cid, sorted(order_ids))))

    out = ps.create_combined_pix("C1")

    assert out["saldo_antes"] == 50.0
    assert out["credito_aplicado"] == 50.0
    assert out["cobranca"] == 150.0
    assert asaas.created == [150.0]            # Asaas cobrado só pela diferença
    assert out.get("pago_com_credito") is not True
    # reserva pending de 50 abate o saldo
    assert cs.get_balance("C1") == 0.0
    ledger = cs.get_ledger("C1")
    pend = [e for e in ledger if e["tipo"] == "debit" and e["status"] == "pending"]
    assert len(pend) == 1 and pend[0]["valor"] == 50.0
    # serialização: cancelou outras cobranças mantendo os pedidos deste PIX
    assert calls == [("C1", ["P0", "P1"])]


def test_combined_full_coverage(env, monkeypatch):
    asaas, fake, real = env
    cs.add_credit("C1", 300.0, descricao="seed")
    monkeypatch.setattr(ps, "get_client_orders", lambda cid: _orders(120.0, 80.0))
    calls = []
    monkeypatch.setattr(ps, "_supersede_overlapping_charges",
                        lambda cid, order_ids, **kw: calls.append((cid, sorted(order_ids))))

    out = ps.create_combined_pix("C1")

    assert out["cobranca"] == 0.0
    assert out["pago_com_credito"] is True
    assert out["credito_aplicado"] == 200.0
    assert asaas.created == []                 # NÃO chamou Asaas
    assert sorted(fake.paid) == ["P0", "P1"]   # pagamentos marcados paid
    # débito CONFIRMED de 200 -> saldo cai de 300 para 100
    assert cs.get_balance("C1") == 100.0
    # serialização: cancela outras cobranças mesmo na cobertura total
    assert calls == [("C1", ["P0", "P1"])]


def test_combined_full_coverage_marca_pago_no_banco(tmp_path, monkeypatch):
    """Regressão: na cobertura total o UPDATE tem de casar linha de verdade.

    `_mark_paid_with_credit` filtrava por status='pending' — valor que
    `pagamentos.status` nunca assume (CHECK aceita created|sent|paid|failed|
    cancelled). O UPDATE casava 0 linhas e o `add_confirmed_debit` seguinte
    consumia o crédito: saldo sumia e os pedidos ficavam em aberto.

    Roda contra SQLite REAL de ponta a ponta — com `_FakeSb` (que lê só o filtro
    `id`) o filtro de status passa batido e o bug fica invisível.
    """
    db = SQLiteRestClient(db_path=str(tmp_path / "reg.db"))
    cli = db.insert("clientes", {"nome": "Ana", "celular": "5511999"})[0]
    prod = db.insert("produtos", {"nome": "Vestido", "valor_unitario": 60.0})[0]

    amounts = (120.0, 80.0)
    pag_ids = []
    for i, amount in enumerate(amounts):
        # vendas tem UNIQUE (pacote_id, cliente_id) → um pacote por pedido.
        enq = db.insert("enquetes", {"external_poll_id": f"poll_{i}",
                                     "produto_id": prod["id"], "titulo": "Enquete",
                                     "status": "open"})[0]
        pacote = db.insert("pacotes", {"enquete_id": enq["id"], "sequence_no": i + 1,
                                       "status": "approved"})[0]
        venda = db.insert("vendas", {"pacote_id": pacote["id"], "cliente_id": cli["id"],
                                     "produto_id": prod["id"], "qty": 2,
                                     "unit_price": amount / 2, "subtotal": amount,
                                     "total_amount": amount, "status": "approved"})[0]
        pag = db.insert("pagamentos", {"venda_id": venda["id"], "provider": "asaas",
                                       "status": "created"})[0]
        pag_ids.append(pag["id"])

    monkeypatch.setattr(cs, "_client", lambda: db)
    monkeypatch.setattr(ps, "_client", lambda: db)
    monkeypatch.setattr("app.services.runtime_state_service.runtime_state_enabled",
                        lambda: False)
    monkeypatch.setattr(ps, "_supersede_overlapping_charges",
                        lambda cid, order_ids, **kw: None)
    monkeypatch.setattr(ps, "get_client_orders", lambda cid: [
        {"status": "pending", "pagamento_id": pid, "total_amount": amt}
        for pid, amt in zip(pag_ids, amounts)
    ])

    cs.add_credit(cli["id"], 300.0, descricao="seed")

    out = ps.create_combined_pix(cli["id"])

    assert out["pago_com_credito"] is True
    assert out["credito_aplicado"] == 200.0

    rows = db.select_all("pagamentos", columns="id,status,paid_at",
                         filters=[("id", "in", pag_ids)])
    assert sorted(r["status"] for r in rows) == ["paid", "paid"]
    assert all(r["paid_at"] for r in rows)
    # crédito consumido bate com os pedidos efetivamente quitados
    assert cs.get_balance(cli["id"]) == 100.0


def test_combined_no_credit(env, monkeypatch):
    asaas, fake, real = env
    monkeypatch.setattr(ps, "get_client_orders", lambda cid: _orders(120.0))
    calls = []
    monkeypatch.setattr(ps, "_supersede_overlapping_charges",
                        lambda cid, order_ids, **kw: calls.append((cid, sorted(order_ids))))

    out = ps.create_combined_pix("C1")

    assert out["saldo_antes"] == 0.0
    assert out["credito_aplicado"] == 0.0
    assert out["cobranca"] == 120.0
    assert asaas.created == [120.0]
    # nenhum débito criado quando não há crédito
    assert [e for e in cs.get_ledger("C1") if e["tipo"] == "debit"] == []
    # supersede roda mesmo sem crédito aplicado (evita duplo pagamento)
    assert calls == [("C1", ["P0"])]


class _FakeSbIndiv:
    """Serve as queries de get_or_create_pix; credit_service usa SQLite real à parte."""
    def __init__(self, pix_already=False, status="sent"):
        self.pix_already = pix_already
        self.status = status
        self.updates = []
    def select(self, table, columns=None, filters=None, limit=None):
        if table == "pagamentos":
            row = {"id": "P1", "venda_id": "V1", "status": self.status,
                   "provider_payment_id": None, "payment_link": None, "pix_payload": None}
            if self.pix_already:
                row["pix_payload"] = "OLD"; row["payment_link"] = "http://old"
            return [row]
        if table == "vendas":
            return [{"id": "V1", "cliente_id": "C1", "total_amount": 200.0, "qty": 2,
                     "produto": {"nome": "Camisa"}}]
        if table == "clientes":
            return [{"nome": "Ana", "celular": "5511999", "cpf_cnpj": "12345678900"}]
        return []
    def update(self, table, payload, filters=None):
        self.updates.append((table, payload))
        return []
    def select_all(self, table, columns=None, filters=None, order=None):
        return []


# ---------------------------------------------------------------------------
# _cancel_other_open_charges (serialização do crédito)
# ---------------------------------------------------------------------------
#
# Setup: credit_service roda contra SQLite REAL (a remoção do débito pending é
# exercitada de verdade no ledger). portal_service._client() usa um fake DB
# leve (_FakeCancelSb) que devolve as linhas seedadas de pagamentos /
# app_runtime_state e grava update/delete — evita montar a cadeia de FKs
# pesada de vendas/pagamentos (pacote→enquete→produto) só pra esse teste.


class FakeCancelAsaas:
    def __init__(self):
        self.cancelled = []
    def cancel_payment(self, payment_id):
        self.cancelled.append(payment_id)
        return {"id": payment_id, "deleted": True}


class _FakeCancelSb:
    def __init__(self, pagamentos=None, states=None):
        self._pagamentos = pagamentos or []
        self._states = states or []
        self.updates = []
        self.deleted_states = []
    def select_all(self, table, columns=None, filters=None, order=None):
        if table == "pagamentos":
            wanted = None
            for f in filters or []:
                if f[0] == "status" and f[1] == "in":
                    wanted = set(f[2])
            return [r for r in self._pagamentos
                    if wanted is None or r.get("status") in wanted]
        if table == "app_runtime_state":
            return list(self._states)
        return []
    def update(self, table, payload, filters=None):
        self.updates.append((table, payload, dict((f[0], f[2]) for f in (filters or []))))
        if table == "pagamentos":
            pid = dict((f[0], f[2]) for f in (filters or [])).get("id")
            for r in self._pagamentos:
                if str(r.get("id")) == str(pid):
                    r.update(payload)
        return []


def _make_cancel_env(tmp_path, monkeypatch, pagamentos=None, states=None):
    real = SQLiteRestClient(db_path=str(tmp_path / "cancel.db"))
    real.insert("clientes", {"id": "C1", "nome": "Ana", "celular": "5511999"})
    monkeypatch.setattr(cs, "_client", lambda: real)

    fake = _FakeCancelSb(pagamentos=pagamentos, states=states)
    monkeypatch.setattr(ps, "_client", lambda: fake)

    asaas = FakeCancelAsaas()
    monkeypatch.setattr("integrations.asaas.client.AsaasClient", lambda: asaas)

    deleted = []
    monkeypatch.setattr(
        "app.services.runtime_state_service.delete_runtime_state",
        lambda key: deleted.append(key),
    )
    fake.deleted_states = deleted
    return real, fake, asaas, deleted


def test_supersede_cancels_individual_in_target(tmp_path, monkeypatch):
    real, fake, asaas, _ = _make_cancel_env(
        tmp_path, monkeypatch,
        pagamentos=[{"id": "PA", "provider_payment_id": "pay_old", "status": "sent",
                     "venda": {"cliente_id": "C1"}}],
    )
    cs.add_credit("C1", 100.0, descricao="seed")
    cs.add_pending_debit("C1", 30.0, pagamento_id="PA")

    ps._supersede_overlapping_charges("C1", order_ids={"PA"})

    assert "pay_old" in asaas.cancelled
    row = [r for r in fake._pagamentos if r["id"] == "PA"][0]
    assert row["provider_payment_id"] is None
    assert row["status"] == "created"
    assert [e for e in cs.get_ledger("C1") if e["tipo"] == "debit"] == []


def test_supersede_leaves_nonoverlapping_individual(tmp_path, monkeypatch):
    real, fake, asaas, _ = _make_cancel_env(
        tmp_path, monkeypatch,
        pagamentos=[{"id": "PA", "provider_payment_id": "pay_old", "status": "sent",
                     "venda": {"cliente_id": "C1"}}],
    )
    cs.add_credit("C1", 100.0, descricao="seed")
    cs.add_pending_debit("C1", 30.0, pagamento_id="PA")

    # alvo é OUTRO pedido — PA não se sobrepõe → não cancela
    ps._supersede_overlapping_charges("C1", order_ids={"PB"})

    assert asaas.cancelled == []
    row = [r for r in fake._pagamentos if r["id"] == "PA"][0]
    assert row["provider_payment_id"] == "pay_old"
    pend = [e for e in cs.get_ledger("C1") if e["tipo"] == "debit" and e["status"] == "pending"]
    assert len(pend) == 1


def test_supersede_other_client_untouched(tmp_path, monkeypatch):
    real, fake, asaas, _ = _make_cancel_env(
        tmp_path, monkeypatch,
        pagamentos=[{"id": "PA", "provider_payment_id": "pay_old", "status": "sent",
                     "venda": {"cliente_id": "C2"}}],
    )
    ps._supersede_overlapping_charges("C1", order_ids={"PA"})
    assert asaas.cancelled == []


def test_supersede_cancels_overlapping_combined(tmp_path, monkeypatch):
    real, fake, asaas, deleted = _make_cancel_env(
        tmp_path, monkeypatch,
        states=[{"key": "combined_pix_payX",
                 "payload_json": {"pagamento_ids": ["PB", "PC"], "cliente_id": "C1"}}],
    )
    cs.add_credit("C1", 100.0, descricao="seed")
    cs.add_pending_debit("C1", 60.0, asaas_payment_id="payX")

    # alvo inclui PB → sobrepõe o combinado → cancela
    ps._supersede_overlapping_charges("C1", order_ids={"PB"})

    assert "payX" in asaas.cancelled
    assert "combined_pix_payX" in deleted
    assert [e for e in cs.get_ledger("C1") if e["tipo"] == "debit"] == []


def test_supersede_leaves_disjoint_combined(tmp_path, monkeypatch):
    real, fake, asaas, deleted = _make_cancel_env(
        tmp_path, monkeypatch,
        states=[{"key": "combined_pix_payX",
                 "payload_json": {"pagamento_ids": ["PB", "PC"], "cliente_id": "C1"}}],
    )
    cs.add_credit("C1", 100.0, descricao="seed")
    cs.add_pending_debit("C1", 60.0, asaas_payment_id="payX")

    # alvo é PZ, sem sobreposição → mantém o combinado
    ps._supersede_overlapping_charges("C1", order_ids={"PZ"})

    assert asaas.cancelled == []
    assert deleted == []
    pend = [e for e in cs.get_ledger("C1") if e["tipo"] == "debit" and e["status"] == "pending"]
    assert len(pend) == 1


def test_supersede_keeps_own_asaas_id(tmp_path, monkeypatch):
    real, fake, asaas, deleted = _make_cancel_env(
        tmp_path, monkeypatch,
        states=[{"key": "combined_pix_payX",
                 "payload_json": {"pagamento_ids": ["PB"], "cliente_id": "C1"}}],
    )
    cs.add_credit("C1", 100.0, descricao="seed")
    cs.add_pending_debit("C1", 60.0, asaas_payment_id="payX")

    # keep_asaas_id preserva o próprio combinado mesmo com sobreposição
    ps._supersede_overlapping_charges("C1", order_ids={"PB"}, keep_asaas_id="payX")

    assert asaas.cancelled == []
    assert deleted == []


def test_supersede_combined_payload_as_json_string(tmp_path, monkeypatch):
    import json
    real, fake, asaas, deleted = _make_cancel_env(
        tmp_path, monkeypatch,
        states=[{"key": "combined_pix_payY",
                 "payload_json": json.dumps({"pagamento_ids": ["PB"], "cliente_id": "C1"})}],
    )
    cs.add_credit("C1", 100.0, descricao="seed")
    cs.add_pending_debit("C1", 60.0, asaas_payment_id="payY")

    ps._supersede_overlapping_charges("C1", order_ids={"PB"})

    assert "payY" in asaas.cancelled
    assert "combined_pix_payY" in deleted


def test_individual_partial_credit(tmp_path, monkeypatch):
    from app.services.sqlite_service import SQLiteRestClient
    real = SQLiteRestClient(db_path=str(tmp_path / "i1.db"))
    real.insert("clientes", {"id": "C1", "nome": "Ana", "celular": "5511999"})
    monkeypatch.setattr(cs, "_client", lambda: real)
    cs.add_credit("C1", 50.0, descricao="seed")

    fake = _FakeSbIndiv()
    monkeypatch.setattr(ps, "_client", lambda: fake)
    asaas = FakeAsaas()
    monkeypatch.setattr("integrations.asaas.client.AsaasClient", lambda: asaas)
    calls = []
    monkeypatch.setattr(ps, "_supersede_overlapping_charges",
                        lambda cid, order_ids, **kw: calls.append((cid, sorted(order_ids))))

    out = ps.get_or_create_pix("P1", "C1")

    assert out["credito_aplicado"] == 50.0
    assert out["cobranca"] == 150.0
    assert asaas.created == [150.0]
    assert cs.get_balance("C1") == 0.0   # reserva pending abate o saldo
    pend = [e for e in cs.get_ledger("C1") if e["tipo"] == "debit" and e["status"] == "pending"]
    assert len(pend) == 1 and pend[0]["valor"] == 50.0
    # serialização: cancela outras cobranças mantendo este pagamento
    assert calls == [("C1", ["P1"])]


def test_individual_full_coverage(tmp_path, monkeypatch):
    from app.services.sqlite_service import SQLiteRestClient
    real = SQLiteRestClient(db_path=str(tmp_path / "i2.db"))
    real.insert("clientes", {"id": "C1", "nome": "Ana", "celular": "5511999"})
    monkeypatch.setattr(cs, "_client", lambda: real)
    cs.add_credit("C1", 500.0, descricao="seed")

    fake = _FakeSbIndiv()
    monkeypatch.setattr(ps, "_client", lambda: fake)
    asaas = FakeAsaas()
    monkeypatch.setattr("integrations.asaas.client.AsaasClient", lambda: asaas)
    calls = []
    monkeypatch.setattr(ps, "_supersede_overlapping_charges",
                        lambda cid, order_ids, **kw: calls.append((cid, sorted(order_ids))))

    out = ps.get_or_create_pix("P1", "C1")

    assert out["pago_com_credito"] is True
    assert out["cobranca"] == 0.0
    assert asaas.created == []
    assert cs.get_balance("C1") == 300.0   # debit confirmado de 200
    assert any(t == "pagamentos" and p.get("status") == "paid" for t, p in fake.updates)
    # serialização: cancela outras cobranças mantendo este pagamento
    assert calls == [("C1", ["P1"])]


def test_individual_reentrancy_does_not_reapply(tmp_path, monkeypatch):
    from app.services.sqlite_service import SQLiteRestClient
    real = SQLiteRestClient(db_path=str(tmp_path / "i3.db"))
    real.insert("clientes", {"id": "C1", "nome": "Ana", "celular": "5511999"})
    monkeypatch.setattr(cs, "_client", lambda: real)
    cs.add_credit("C1", 1000.0, descricao="seed")
    # débito pendente já registrado de uma geração anterior (R$50 sobre os R$200)
    cs.add_pending_debit("C1", 50.0, pagamento_id="P1", descricao="anterior")

    fake = _FakeSbIndiv(pix_already=True)
    monkeypatch.setattr(ps, "_client", lambda: fake)
    asaas = FakeAsaas()
    monkeypatch.setattr("integrations.asaas.client.AsaasClient", lambda: asaas)
    calls = []
    monkeypatch.setattr(ps, "_supersede_overlapping_charges",
                        lambda cid, order_ids, **kw: calls.append((cid, sorted(order_ids))))

    saldo_before = cs.get_balance("C1")
    out = ps.get_or_create_pix("P1", "C1")

    assert asaas.created == []                 # não criou novo PIX
    assert out.get("pago_com_credito") is not True
    assert out["credito_aplicado"] == 50.0     # reporta o débito já registrado
    assert out["cobranca"] == 150.0            # 200 - 50
    # nenhum débito novo, nada marcado paid
    assert cs.get_balance("C1") == saldo_before
    assert not any(p.get("status") == "paid" for _, p in fake.updates)
    debits = [e for e in cs.get_ledger("C1") if e["tipo"] == "debit"]
    assert len(debits) == 1                    # continua só o débito anterior
    # reentrância (PIX já existente) não aplica crédito novo → não serializa
    assert calls == []


def test_paid_order_without_charge_is_not_recharged(tmp_path, monkeypatch):
    """Regressão Naianny 9591: pedido quitado 100% com crédito fica paid SEM cobrança
    (nem pix_payload, nem provider_payment_id). Reabrir o pedido não pode gerar
    cobrança nova nem mexer no saldo — o estado 'pago sem cobrança' era
    indistinguível de 'nunca cobrado' e virava PIX pelo valor não coberto."""
    from app.services.sqlite_service import SQLiteRestClient
    real = SQLiteRestClient(db_path=str(tmp_path / "paid.db"))
    real.insert("clientes", {"id": "C1", "nome": "Ana", "celular": "5511999"})
    monkeypatch.setattr(cs, "_client", lambda: real)
    # quitação anterior do pedido de R$200; sobra saldo insuficiente pro total
    cs.add_credit("C1", 250.0, descricao="seed")
    cs.add_confirmed_debit("C1", 200.0, pagamento_id="P1", descricao="Pago com crédito")
    assert cs.get_balance("C1") == 50.0

    fake = _FakeSbIndiv(status="paid")
    monkeypatch.setattr(ps, "_client", lambda: fake)
    asaas = FakeAsaas()
    monkeypatch.setattr("integrations.asaas.client.AsaasClient", lambda: asaas)
    calls = []
    monkeypatch.setattr(ps, "_supersede_overlapping_charges",
                        lambda cid, order_ids, **kw: calls.append((cid, sorted(order_ids))))

    out = ps.get_or_create_pix("P1", "C1")

    assert asaas.created == []                     # nenhuma cobrança nova no Asaas
    assert out["status"] == "paid"
    assert out["cobranca"] == 0.0
    assert cs.get_balance("C1") == 50.0            # saldo intacto
    assert calls == []                             # não supersede nada
    assert not any(p.get("status") == "sent" for _, p in fake.updates)
    debits = [e for e in cs.get_ledger("C1") if e["tipo"] == "debit"]
    assert len(debits) == 1                        # só a quitação original


def test_paid_order_with_pix_still_shows_qr(tmp_path, monkeypatch):
    """Pedido pago via PIX continua devolvendo o QR ao reabrir — a trava de 'paid'
    vale só pra quitação por crédito (sem cobrança), não pode engolir este caso."""
    from app.services.sqlite_service import SQLiteRestClient
    real = SQLiteRestClient(db_path=str(tmp_path / "paidpix.db"))
    real.insert("clientes", {"id": "C1", "nome": "Ana", "celular": "5511999"})
    monkeypatch.setattr(cs, "_client", lambda: real)

    fake = _FakeSbIndiv(pix_already=True, status="paid")
    monkeypatch.setattr(ps, "_client", lambda: fake)
    asaas = FakeAsaas()
    monkeypatch.setattr("integrations.asaas.client.AsaasClient", lambda: asaas)

    out = ps.get_or_create_pix("P1", "C1")

    assert out["pix_payload"] == "OLD"
    assert out["status"] == "paid"
    assert asaas.created == []
    assert not any(p.get("status") == "sent" for _, p in fake.updates)


def test_apply_credit_clamps_negative_balance(tmp_path, monkeypatch):
    from app.services.sqlite_service import SQLiteRestClient
    real = SQLiteRestClient(db_path=str(tmp_path / "clamp.db"))
    real.insert("clientes", {"id": "C1", "nome": "Ana", "celular": "5511999"})
    monkeypatch.setattr(cs, "_client", lambda: real)
    # força saldo negativo: crédito 100, mas dois débitos confirmados de 100
    cs.add_credit("C1", 100.0, descricao="seed")
    cs.add_confirmed_debit("C1", 100.0, pagamento_id="D1")
    cs.add_confirmed_debit("C1", 100.0, pagamento_id="D2")
    assert cs.get_balance("C1") == -100.0

    saldo, aplicado, cobranca = ps._apply_credit("C1", 204.0)
    assert saldo == -100.0        # bruto, transparente
    assert aplicado == 0.0        # nunca aplica crédito negativo
    assert cobranca == 204.0      # cobra exatamente o total, nunca a mais


def test_two_individuals_different_orders_coexist(tmp_path, monkeypatch):
    # Regressão Sarah (7 abertas): gerar PIX de 2 pedidos distintos não cancela um ao outro.
    real, fake, asaas, _ = _make_cancel_env(
        tmp_path, monkeypatch,
        pagamentos=[
            {"id": "PA", "provider_payment_id": "pay_a", "status": "sent", "venda": {"cliente_id": "C1"}},
            {"id": "PB", "provider_payment_id": "pay_b", "status": "sent", "venda": {"cliente_id": "C1"}},
        ],
    )
    # gerar o de PA supersede só PA; PB (sem sobreposição) fica intacto
    ps._supersede_overlapping_charges("C1", order_ids={"PA"})
    assert asaas.cancelled == ["pay_a"]     # só o alvo
    assert "pay_b" not in asaas.cancelled   # o outro pedido segue pagável


def test_find_active_combined_exact_match(tmp_path, monkeypatch):
    real, fake, asaas, _ = _make_cancel_env(
        tmp_path, monkeypatch,
        states=[{"key": "combined_pix_payX",
                 "payload_json": {"pagamento_ids": ["PB", "PC"], "cliente_id": "C1"}}],
    )
    assert ps._find_active_combined("C1", {"PB", "PC"}) == "payX"
    assert ps._find_active_combined("C1", {"PB"}) is None          # subconjunto não reusa
    assert ps._find_active_combined("C2", {"PB", "PC"}) is None     # outro cliente


def test_combined_reuse_does_not_double_reserve(tmp_path, monkeypatch):
    """create_combined_pix, ao encontrar um combinado ativo cobrindo exatamente os
    mesmos pedidos, deve re-buscar o PIX no Asaas e NUNCA criar uma nova reserva
    de crédito — só reconstrói saldo_antes/credito_aplicado a partir do débito já
    registrado (get_applied_credit_by_asaas)."""
    real = SQLiteRestClient(db_path=str(tmp_path / "reuse.db"))
    real.insert("clientes", {"id": "C1", "nome": "Ana", "celular": "5511999"})
    monkeypatch.setattr(cs, "_client", lambda: real)
    # reserva já aplicada por uma geração anterior do mesmo combinado
    cs.add_credit("C1", 50.0, descricao="seed")
    cs.add_pending_debit("C1", 50.0, asaas_payment_id="payX", descricao="reserva combinada anterior")

    fake = _FakeCancelSb(states=[{"key": "combined_pix_payX",
                                   "payload_json": {"pagamento_ids": ["P0", "P1"], "cliente_id": "C1"}}])
    monkeypatch.setattr(ps, "_client", lambda: fake)

    asaas = FakeAsaas()
    monkeypatch.setattr("integrations.asaas.client.AsaasClient", lambda: asaas)

    # mesmos pedidos (P0, P1) do combinado ativo -> _find_active_combined deve reusar "payX"
    monkeypatch.setattr(ps, "get_client_orders", lambda cid: _orders(120.0, 80.0))

    out = ps.create_combined_pix("C1")

    assert out["asaas_id"] == "payX"
    assert out["credito_aplicado"] == 50.0
    assert out["saldo_antes"] == 50.0     # get_balance (0, já reservado) + credito_ja (50)
    assert out["cobranca"] == 150.0       # 200 - 50
    assert out["pago_com_credito"] is False
    assert out["pix_payload"] == "PIXPAYLOAD"
    assert out["payment_link"] == "http://link"
    assert asaas.created == []            # não criou PIX novo — só re-buscou o existente

    # nenhuma nova reserva: ledger continua com exatamente o débito seedado
    debits = [e for e in cs.get_ledger("C1") if e["tipo"] == "debit"]
    assert len(debits) == 1
    assert debits[0]["valor"] == 50.0
    assert debits[0]["status"] == "pending"
    assert cs.get_balance("C1") == 0.0     # saldo pós-reserva permanece inalterado
