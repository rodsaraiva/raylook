# Crédito: modelo de reserva — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fazer a reserva de crédito (débito `pending`) abater do saldo e trocar o cascade cego por exclusão escopada à sobreposição de pedidos, para que clientes com crédito consigam pagar todas as suas ordens sem dupla aplicação nem saldo negativo.

**Architecture:** O saldo (`credit_service.get_balance`) passa a ser a fonte única: `SUM(credit confirmed) − SUM(debit confirmed) − SUM(debit pending)`. Com a reserva abatendo o saldo, dupla aplicação e saldo negativo ficam impossíveis por construção. `_cancel_other_open_charges` (cancelava TODAS as outras cobranças) vira `_supersede_overlapping_charges` (cancela só cobranças cujo conjunto de pedidos se sobrepõe). Uma migração one-off limpa as 8 reservas órfãs e o saldo −138 da MILENA **antes** do deploy.

**Tech Stack:** Python 3.12, FastAPI, SQLite (dev/test) espelhando Postgres (prod), pytest com SQLite real (sem mock de DB), Asaas stub via `RAYLOOK_SANDBOX`.

**Spec:** `docs/superpowers/specs/2026-07-07-credito-modelo-reserva-design.md`

## Global Constraints

- Testes: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/ -v`. DB real (SQLite), nunca mock de DB. Asaas/`get_client_orders` mockados nos testes de portal.
- Rodar comando de teste sempre com prefixo `PYTHONPATH=.venv/lib/python3.12/site-packages:.` se o ambiente exigir (ver CLAUDE.md).
- Migração em prod: `BEGIN; … COMMIT;` com pré-check; `ROLLBACK` se o pré-check não zerar. Raylook é isolado — não usa `alana_staging`.
- Deploy só via GitHub Actions (push em `main`). Nunca `docker service update` manual.
- Créditos sempre inseridos como `confirmed` (nunca há `credit pending`); só débitos têm `pending`.
- Money-critical: cada task termina com a suíte verde antes de commitar.

---

## File Structure

- `app/services/credit_service.py` — `get_balance` e `list_balances` passam a descontar `pending` (Task 1).
- `app/services/portal_service.py` — `_apply_credit` com clamp (Task 2); `_cancel_other_open_charges` → `_supersede_overlapping_charges` (Task 3); wiring em `get_or_create_pix`/`create_combined_pix` + idempotência do combinado (Task 4).
- `tests/unit/test_credit_service.py` — ajustar teste de pending (Task 1).
- `tests/unit/test_portal_credit.py` — ajustar saldos e trocar testes de cancelamento por sobreposição (Tasks 2–4).
- `deploy/migrations/2026-07-07-credito-cleanup.sql` — migração one-off (Task 5, novo arquivo).

---

## Task 1: Saldo desconta reservas (`get_balance` + `list_balances`)

**Files:**
- Modify: `app/services/credit_service.py:35-46` (`get_balance`), `:60-87` (`list_balances`)
- Test: `tests/unit/test_credit_service.py:34-38`

**Interfaces:**
- Produces: `get_balance(cliente_id: str) -> float` agora = `SUM(credit confirmed) − SUM(debit confirmed) − SUM(debit pending)`. `list_balances() -> List[dict]` idem (saldo disponível, já descontadas reservas), continua listando só saldo > 0.

- [ ] **Step 1: Ajustar o teste existente para a nova semântica**

Em `tests/unit/test_credit_service.py`, substituir `test_pending_debit_not_counted` (linhas 34-38) por:

```python
def test_pending_debit_is_reserved(db):
    _, cid = db
    cs.add_credit(cid, 100.0)
    cs.add_pending_debit(cid, 30.0, pagamento_id="P1")
    # reserva (pending) abate o saldo disponível
    assert cs.get_balance(cid) == 70.0
```

- [ ] **Step 2: Rodar o teste e confirmar que falha**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_credit_service.py::test_pending_debit_is_reserved -v`
Expected: FAIL — `assert 100.0 == 70.0` (get_balance ainda ignora pending).

- [ ] **Step 3: Implementar o desconto de pending em `get_balance`**

Substituir `get_balance` (linhas 35-46) por:

```python
def get_balance(cliente_id: str) -> float:
    sb = _client()
    rows = sb.select_all(
        "creditos",
        columns="tipo,valor,status",
        filters=[("cliente_id", "eq", cliente_id),
                 ("status", "in", ["confirmed", "pending"])],
    )
    total = 0.0
    for r in rows or []:
        v = float(r.get("valor") or 0)
        if r.get("tipo") == "credit":
            if r.get("status") == "confirmed":   # créditos só contam confirmados
                total += v
        else:                                    # débito: pending E confirmed reservam/abatem
            total -= v
    return round(total, 2)
```

- [ ] **Step 4: Aplicar a mesma regra em `list_balances`**

Em `list_balances` (linhas 60-87), trocar o filtro para incluir pending e ajustar a agregação. Substituir o bloco:

```python
    rows = sb.select_all(
        "creditos",
        columns="cliente_id,tipo,valor,cliente:cliente_id(nome,celular)",
        filters=[("status", "eq", "confirmed")],
    )
```

por:

```python
    rows = sb.select_all(
        "creditos",
        columns="cliente_id,tipo,valor,status,cliente:cliente_id(nome,celular)",
        filters=[("status", "in", ["confirmed", "pending"])],
    )
```

e trocar a linha da soma:

```python
        v = float(r.get("valor") or 0)
        entry["saldo"] += v if r.get("tipo") == "credit" else -v
```

por (crédito só confirmado soma; débito de qualquer status abate):

```python
        v = float(r.get("valor") or 0)
        if r.get("tipo") == "credit":
            entry["saldo"] += v if r.get("status") == "confirmed" else 0.0
        else:
            entry["saldo"] -= v
```

- [ ] **Step 5: Rodar os testes de credit_service e confirmar verde**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_credit_service.py -v`
Expected: PASS (todos). `test_confirm_debit_subtracts`, `test_pending_debit_dedup`, `test_confirm_debit_by_asaas_id`, `test_list_balances_positive_only` continuam válidos (o saldo final não muda; só a contagem intermediária de pending passa a valer).

- [ ] **Step 6: Ajustar as duas asserções de saldo dos testes de portal quebradas por esta mudança**

Em `tests/unit/test_portal_credit.py`:
- `test_combined_partial_credit`, linha 81: trocar `assert cs.get_balance("C1") == 50.0` por `assert cs.get_balance("C1") == 0.0` e o comentário para `# reserva pending de 50 abate o saldo`.
- `test_individual_partial_credit`, linha 336: trocar `assert cs.get_balance("C1") == 50.0   # pending não conta` por `assert cs.get_balance("C1") == 0.0   # reserva pending abate o saldo`.

- [ ] **Step 7: Rodar a suíte inteira e confirmar verde**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/ -v`
Expected: PASS (os testes de cancelamento ainda batem no `_cancel_other_open_charges` atual — intactos nesta task).

- [ ] **Step 8: Commit**

```bash
git add app/services/credit_service.py tests/unit/test_credit_service.py tests/unit/test_portal_credit.py
git commit -m "fix(credit): reserva pending abate o saldo (get_balance + list_balances)

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Task 2: Clamp de saldo negativo em `_apply_credit`

**Files:**
- Modify: `app/services/portal_service.py:726-732` (`_apply_credit`)
- Test: `tests/unit/test_portal_credit.py` (novo teste)

**Interfaces:**
- Consumes: `credit_service.get_balance` (Task 1).
- Produces: `_apply_credit(cliente_id, total) -> (saldo, aplicado, cobranca)` com `aplicado = min(max(saldo,0), total)`. `saldo` retornado permanece o valor bruto (transparência); `aplicado`/`cobranca` nunca ultrapassam `total`.

- [ ] **Step 1: Escrever o teste do clamp**

Adicionar ao fim de `tests/unit/test_portal_credit.py`:

```python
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
```

- [ ] **Step 2: Rodar e confirmar que falha**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_portal_credit.py::test_apply_credit_clamps_negative_balance -v`
Expected: FAIL — `aplicado == -100.0` e `cobranca == 304.0` (cobra a mais).

- [ ] **Step 3: Implementar o clamp**

Em `app/services/portal_service.py`, `_apply_credit` (linhas 726-732), trocar:

```python
    aplicado = round(min(saldo, total), 2)
```

por:

```python
    aplicado = round(min(max(saldo, 0.0), total), 2)
```

- [ ] **Step 4: Rodar e confirmar verde**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_portal_credit.py::test_apply_credit_clamps_negative_balance -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/services/portal_service.py tests/unit/test_portal_credit.py
git commit -m "fix(credit): clamp de saldo negativo em _apply_credit (nunca cobra a mais)

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Task 3: `_supersede_overlapping_charges` (exclusão por sobreposição)

Substitui `_cancel_other_open_charges` por uma versão que cancela só cobranças cujo conjunto de pedidos se sobrepõe ao alvo.

**Files:**
- Modify: `app/services/portal_service.py:735-814` (renomear/reescrever `_cancel_other_open_charges`)
- Test: `tests/unit/test_portal_credit.py:153-313` (bloco de testes de cancelamento)

**Interfaces:**
- Consumes: `credit_service.remove_pending_debit`, `runtime_state_service.delete_runtime_state`, `AsaasClient.cancel_payment`.
- Produces: `_supersede_overlapping_charges(cliente_id: str, order_ids, *, keep_asaas_id: Optional[str] = None) -> None`. Cancela: (a) pagamentos individuais vivos (`created`/`sent`) do cliente cujo `id ∈ order_ids`; (b) combinados do cliente cujo `payload.pagamento_ids ∩ order_ids ≠ ∅` (exceto `keep_asaas_id`). Sempre libera a reserva pending da cobrança cancelada.

- [ ] **Step 1: Reescrever os testes de cancelamento para a semântica de sobreposição**

Em `tests/unit/test_portal_credit.py`, substituir os testes `test_cancel_individual_charge`, `test_cancel_skips_kept_pagamento`, `test_cancel_other_client_untouched`, `test_cancel_combined_charge`, `test_cancel_combined_skips_when_covers_only_keep`, `test_cancel_combined_payload_as_json_string` (linhas 219-313) por:

```python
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
```

- [ ] **Step 2: Rodar e confirmar que falham (função ainda não existe)**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_portal_credit.py -k supersede -v`
Expected: FAIL — `AttributeError: module 'app.services.portal_service' has no attribute '_supersede_overlapping_charges'`.

- [ ] **Step 3: Reescrever a função em `portal_service.py`**

Substituir toda a função `_cancel_other_open_charges` (linhas 735-814) por:

```python
def _supersede_overlapping_charges(cliente_id: str, order_ids, *, keep_asaas_id=None) -> None:
    """Cancela cobranças vivas do cliente cujo conjunto de pedidos se sobrepõe a
    order_ids. Individuais cobrem {próprio pagamento}; combinados cobrem
    payload.pagamento_ids. Sempre libera a reserva pending da cobrança cancelada.

    Substitui o antigo cascade cego: aqui só cai quem realmente sobrepõe, então
    dois PIX individuais de pedidos diferentes coexistem.
    """
    import json

    from app.services import credit_service
    from app.services.runtime_state_service import delete_runtime_state
    from integrations.asaas.client import AsaasClient

    target = set(str(x) for x in (order_ids or []))
    if not target:
        return
    client = _client()
    asaas = AsaasClient()

    # 1) pagamentos individuais vivos: cobrem exatamente o próprio pagamento
    rows = client.select_all(
        "pagamentos",
        columns="id,provider_payment_id,status,venda:venda_id(cliente_id)",
        filters=[("status", "in", ["created", "sent"])],
    ) or []
    for p in rows:
        pid = str(p.get("id") or "")
        if not pid or pid not in target:
            continue
        venda = p.get("venda")
        if isinstance(venda, list):
            venda = venda[0] if venda else {}
        if str((venda or {}).get("cliente_id") or "") != str(cliente_id):
            continue
        prov = p.get("provider_payment_id")
        if prov:
            try:
                asaas.cancel_payment(prov)
            except Exception:
                logger.warning("supersede: falha ao cancelar Asaas %s", prov, exc_info=True)
        client.update(
            "pagamentos",
            {"provider_payment_id": None, "payment_link": None, "pix_payload": None,
             "due_date": None, "status": "created", "updated_at": _now().isoformat()},
            filters=[("id", "eq", pid)],
        )
        credit_service.remove_pending_debit(pagamento_id=pid)

    # 2) combinados do cliente que se sobrepõem ao alvo
    states = client.select_all(
        "app_runtime_state",
        columns="key,payload_json",
        filters=[("key", "like", f"{COMBINED_PIX_STATE_PREFIX}%")],
    ) or []
    for st in states:
        key = st.get("key") or ""
        payload = st.get("payload_json") or {}
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except Exception:
                payload = {}
        if str(payload.get("cliente_id") or "") != str(cliente_id):
            continue
        asaas_id = key[len(COMBINED_PIX_STATE_PREFIX):]
        if keep_asaas_id and asaas_id == keep_asaas_id:
            continue
        pag_ids = set(str(x) for x in (payload.get("pagamento_ids") or []))
        if pag_ids.isdisjoint(target):
            continue  # sem sobreposição → mantém
        if asaas_id:
            try:
                asaas.cancel_payment(asaas_id)
            except Exception:
                logger.warning("supersede: falha ao cancelar combinado %s", asaas_id, exc_info=True)
            credit_service.remove_pending_debit(asaas_payment_id=asaas_id)
        try:
            delete_runtime_state(key)
        except Exception:
            logger.warning("supersede: falha ao apagar runtime_state %s", key, exc_info=True)
```

- [ ] **Step 4: Rodar os testes de supersede e confirmar verde**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_portal_credit.py -k supersede -v`
Expected: PASS (7 testes).

- [ ] **Step 5: Confirmar que a suíte quebra só onde esperado (wiring pendente)**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/ -v`
Expected: FAIL nos testes que ainda monkeypatcham `_cancel_other_open_charges` (`test_combined_partial_credit`, `test_combined_full_coverage`, `test_combined_no_credit`, `test_individual_partial_credit`, `test_individual_full_coverage`, `test_individual_reentrancy_does_not_reapply`) — serão corrigidos na Task 4. Nenhuma outra falha.

- [ ] **Step 6: Commit**

```bash
git add app/services/portal_service.py tests/unit/test_portal_credit.py
git commit -m "fix(credit): exclusão por sobreposição substitui o cascade cego

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Task 4: Wiring nos geradores de PIX + idempotência do combinado

**Files:**
- Modify: `app/services/portal_service.py:605-682` (`get_or_create_pix`), `:828-909` (`create_combined_pix`)
- Test: `tests/unit/test_portal_credit.py` (combined/individual)

**Interfaces:**
- Consumes: `_supersede_overlapping_charges` (Task 3), `_apply_credit` (Task 2).
- Produces: `get_or_create_pix` e `create_combined_pix` chamam `_supersede_overlapping_charges` **incondicionalmente** (não gated por crédito). `create_combined_pix` reusa um combinado ativo que cubra exatamente o mesmo conjunto de pedidos pendentes, via helper `_find_active_combined(cliente_id, pagamento_ids) -> Optional[str]` (retorna o `asaas_id` ou None).

- [ ] **Step 1: Atualizar os testes de combinado/individual para a nova assinatura e semântica**

Em `tests/unit/test_portal_credit.py`, nos 6 testes que hoje monkeypatcham `_cancel_other_open_charges`, trocar o monkeypatch e as asserções `calls`:

Trocar todas as ocorrências de:
```python
    calls = []
    monkeypatch.setattr(ps, "_cancel_other_open_charges",
                        lambda cid, keep_pagamento_ids: calls.append((cid, list(keep_pagamento_ids))))
```
por:
```python
    calls = []
    monkeypatch.setattr(ps, "_supersede_overlapping_charges",
                        lambda cid, order_ids, **kw: calls.append((cid, sorted(order_ids))))
```

E ajustar as asserções finais de cada teste:
- `test_combined_partial_credit` (linha 86): `assert calls == [("C1", ["P0", "P1"])]`
- `test_combined_full_coverage` (linha 107): `assert calls == [("C1", ["P0", "P1"])]`
- `test_combined_no_credit` (linha 126): trocar `assert calls == []` por `assert calls == [("C1", ["P0"])]` (agora supersede roda mesmo sem crédito).
- `test_individual_partial_credit` (linha 340): `assert calls == [("C1", ["P1"])]`
- `test_individual_full_coverage` (linha 366): `assert calls == [("C1", ["P1"])]`
- `test_individual_reentrancy_does_not_reapply` (linha 399): mantém `assert calls == []` (reentrância retorna cedo, não supersede).

- [ ] **Step 2: Rodar e confirmar que falham (wiring antigo ainda chama a função removida)**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_portal_credit.py -k "combined or individual" -v`
Expected: FAIL — o código ainda chama `_cancel_other_open_charges` (removido na Task 3) → `AttributeError`, e `calls` fica vazio onde deveria ter 1 chamada.

- [ ] **Step 3: Wiring no `get_or_create_pix`**

Em `app/services/portal_service.py`, no bloco que cria cobrança nova (hoje linhas 605-609), trocar:

```python
    # Nenhuma cobrança Asaas ainda → único ponto onde o crédito é avaliado
    saldo_antes, credito_aplicado, cobranca = _apply_credit(cliente_id, total)

    if credito_aplicado > 0:
        _cancel_other_open_charges(cliente_id, keep_pagamento_ids=[pagamento["id"]])
```

por:

```python
    # Nenhuma cobrança Asaas ainda → único ponto onde o crédito é avaliado.
    # Supersede PRIMEIRO: cancela um combinado vivo que contenha este pedido e
    # libera a reserva dele, para o crédito liberado poder ser reaplicado aqui.
    # (incondicional: evita duplo pagamento mesmo sem crédito aplicado.)
    _supersede_overlapping_charges(cliente_id, order_ids={pagamento["id"]})
    saldo_antes, credito_aplicado, cobranca = _apply_credit(cliente_id, total)
```

- [ ] **Step 4: Wiring no `create_combined_pix` + idempotência**

Em `create_combined_pix`, trocar o bloco (hoje linhas 842-845):

```python
    saldo_antes, credito_aplicado, cobranca = _apply_credit(cliente_id, total)

    if credito_aplicado > 0:
        _cancel_other_open_charges(cliente_id, keep_pagamento_ids=pagamento_ids)
```

por:

```python
    # idempotência: se já há um combinado ativo cobrindo exatamente estes pedidos,
    # reusa (re-busca o PIX no Asaas) em vez de criar outro e vazar reserva.
    reuse_asaas_id = _find_active_combined(cliente_id, set(pagamento_ids))
    if reuse_asaas_id:
        from integrations.asaas.client import AsaasClient
        asaas = AsaasClient()
        pix_data = asaas.get_payment_pix_with_retry(reuse_asaas_id)
        saldo_antes = credit_service.get_balance(cliente_id)
        credito_ja = credit_service.get_applied_credit_by_asaas(reuse_asaas_id)
        pix_payload = pix_data.get("pix_payload") or ""
        return {
            "pix_payload": pix_payload,
            "payment_link": pix_data.get("paymentLink") or "",
            "qr_code_base64": _generate_qr_base64(pix_payload) if pix_payload else "",
            "total": total, "item_count": item_count,
            "saldo_antes": round(saldo_antes + credito_ja, 2),
            "credito_aplicado": credito_ja,
            "cobranca": round(total - credito_ja, 2),
            "pago_com_credito": False, "asaas_id": reuse_asaas_id,
        }

    # supersede PRIMEIRO: cancela individuais vivos e combinados anteriores dos
    # pedidos cobertos (incondicional) e libera as reservas, para o crédito
    # liberado poder ser reaplicado no novo combinado.
    _supersede_overlapping_charges(cliente_id, order_ids=pagamento_ids)
    saldo_antes, credito_aplicado, cobranca = _apply_credit(cliente_id, total)
```

- [ ] **Step 5: Adicionar os helpers `_find_active_combined` e `get_applied_credit_by_asaas`**

Em `app/services/portal_service.py`, logo após `_apply_credit` (linha 732), adicionar:

```python
def _find_active_combined(cliente_id: str, pagamento_ids: set) -> Optional[str]:
    """Retorna o asaas_id de um combinado ativo do cliente que cobre EXATAMENTE
    o conjunto pagamento_ids, ou None. Usado para idempotência do 'pagar tudo'."""
    import json
    client = _client()
    states = client.select_all(
        "app_runtime_state",
        columns="key,payload_json",
        filters=[("key", "like", f"{COMBINED_PIX_STATE_PREFIX}%")],
    ) or []
    want = set(str(x) for x in pagamento_ids)
    for st in states:
        payload = st.get("payload_json") or {}
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except Exception:
                continue
        if str(payload.get("cliente_id") or "") != str(cliente_id):
            continue
        have = set(str(x) for x in (payload.get("pagamento_ids") or []))
        if have == want:
            key = st.get("key") or ""
            return key[len(COMBINED_PIX_STATE_PREFIX):] or None
    return None
```

Em `app/services/credit_service.py`, logo após `get_applied_credit` (linha 172), adicionar o irmão por asaas_id:

```python
def get_applied_credit_by_asaas(asaas_payment_id: str) -> float:
    """Valor do débito (pending ou confirmed) vinculado a asaas_payment_id, ou 0.0."""
    sb = _client()
    found = _existing_debit(sb, None, asaas_payment_id)
    if not found:
        return 0.0
    rows = sb.select("creditos", columns="valor", filters=[("id", "eq", found["id"])], limit=1)
    return float(rows[0].get("valor") or 0) if isinstance(rows, list) and rows else 0.0
```

- [ ] **Step 6: Rodar os testes de combinado/individual e confirmar verde**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_portal_credit.py -v`
Expected: PASS. (Nos testes o `runtime_state_enabled` é `False` e `_find_active_combined` roda contra `_FakeSb`/`_FakeSbIndiv` cujo `select_all` de `app_runtime_state` devolve `[]` → nunca reusa; caminho de criação normal.)

Nota de setup: `_FakeSb` (linhas 25-38) e `_FakeSbIndiv` (129-150) não têm `select_all`. Adicionar a ambos:
```python
    def select_all(self, table, columns=None, filters=None, order=None):
        return []
```

- [ ] **Step 7: Escrever os testes novos de coexistência e idempotência**

Adicionar ao fim de `tests/unit/test_portal_credit.py`:

```python
def test_two_individuals_different_orders_coexist(tmp_path, monkeypatch):
    # Regressão Sarah (7 abertas): gerar PIX de 2 pedidos distintos não cancela um ao outro.
    real, fake, asaas, _ = _make_cancel_env(
        tmp_path, monkeypatch,
        pagamentos=[
            {"id": "PA", "provider_payment_id": "pay_a", "status": "sent", "venda": {"cliente_id": "C1"}},
            {"id": "PB", "provider_payment_id": "pay_b", "status": "sent", "venda": {"cliente_id": "C1"}},
        ],
    )
    # gerar o de PA não pode tocar em PB (sem sobreposição)
    ps._supersede_overlapping_charges("C1", order_ids={"PA"})
    assert asaas.cancelled == ["pay_a"] or asaas.cancelled == []  # nunca cancela pay_b
    assert "pay_b" not in asaas.cancelled


def test_find_active_combined_exact_match(tmp_path, monkeypatch):
    real, fake, asaas, _ = _make_cancel_env(
        tmp_path, monkeypatch,
        states=[{"key": "combined_pix_payX",
                 "payload_json": {"pagamento_ids": ["PB", "PC"], "cliente_id": "C1"}}],
    )
    assert ps._find_active_combined("C1", {"PB", "PC"}) == "payX"
    assert ps._find_active_combined("C1", {"PB"}) is None          # subconjunto não reusa
    assert ps._find_active_combined("C2", {"PB", "PC"}) is None     # outro cliente
```

- [ ] **Step 8: Rodar a suíte inteira e confirmar verde**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/ -v`
Expected: PASS (tudo).

- [ ] **Step 9: Validar UI no browser (sandbox)**

Subir local (`RAYLOOK_SANDBOX=true` default): `PYTHONPATH=.venv/lib/python3.12/site-packages:. python3 main.py`. Abrir portal de um cliente com crédito seedado, gerar PIX individual de 2 pedidos (ambos devem ficar disponíveis) e "pagar tudo"; conferir valores exibidos (saldo, crédito aplicado, cobrança) coerentes. Registrar o resultado.

- [ ] **Step 10: Commit**

```bash
git add app/services/portal_service.py app/services/credit_service.py tests/unit/test_portal_credit.py
git commit -m "fix(credit): wiring da exclusão por sobreposição + combinado idempotente

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Task 5: Migração de dados one-off (limpeza das órfãs + MILENA)

**Files:**
- Create: `deploy/migrations/2026-07-07-credito-cleanup.sql`

**Interfaces:**
- Produces: script SQL idempotente, transacional, com pré-check. Não roda automaticamente; é executado à mão em prod **antes** do deploy do código (a Task 1 faz pending abater saldo — sem a limpeza, as 8 órfãs jogariam saldos a negativo).

- [ ] **Step 1: Escrever o arquivo de migração**

Criar `deploy/migrations/2026-07-07-credito-cleanup.sql`:

```sql
-- Limpeza pré-deploy do modelo de reserva de crédito (2026-07-07).
-- Roda ANTES de subir o código que faz pending abater saldo.
-- Executar no raylook_raylook-postgres (db raylook, user raylook_owner).
-- Revisar a saída do pré-check; só dar COMMIT se zerar. Senão, ROLLBACK.

BEGIN;

-- (1) Apagar as 8 reservas pending órfãs. Auditoria (spec §5.0) confirmou:
--     todos os pedidos cobertos já estão paid/cancelled; cada cliente já tem
--     débito confirmado = crédito. Apagar não coleta nada a menos e devolve
--     o saldo a >= 0.
DELETE FROM creditos
WHERE tipo = 'debit' AND status = 'pending';

-- (2) MILENA (final 6005): remover o débito manual duplicado 'PAGOU DIRETO PELO MP'.
--     O crédito de 138 já foi consumido pelo débito 'Crédito aplicado' da ordem
--     de R$204 (paga). Saldo -138 -> 0.
DELETE FROM creditos
WHERE tipo = 'debit' AND status = 'confirmed'
  AND descricao = 'PAGOU DIRETO PELO MP'
  AND cliente_id = (
    SELECT id FROM clientes
    WHERE regexp_replace(celular, '\D', '', 'g') LIKE '%6005'
  );

-- PRÉ-CHECK: deve retornar 0 linhas (nenhum saldo negativo, nenhuma reserva pending).
SELECT cliente_id,
       SUM(CASE WHEN tipo='credit' THEN valor ELSE -valor END)
         FILTER (WHERE status='confirmed') AS saldo,
       COUNT(*) FILTER (WHERE status='pending') AS pend
FROM creditos
GROUP BY cliente_id
HAVING SUM(CASE WHEN tipo='credit' THEN valor ELSE -valor END)
         FILTER (WHERE status='confirmed') < 0
    OR COUNT(*) FILTER (WHERE status='pending') > 0;

-- Se o SELECT acima veio vazio: COMMIT;  senão: ROLLBACK;
COMMIT;
```

- [ ] **Step 2: Validar a sintaxe do SQL localmente (dry-run leitura)**

Run: revisar o arquivo; confirmar que o `SELECT` de pré-check é o mesmo do spec §5.1 e que os dois `DELETE` estão dentro do `BEGIN`. (Execução real em prod é manual, na Task 6.)

- [ ] **Step 3: Commit**

```bash
git add deploy/migrations/2026-07-07-credito-cleanup.sql
git commit -m "chore(credit): migração one-off — limpa reservas órfãs + saldo -138 MILENA

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Task 6: Deploy e verificação em produção

**Files:** nenhum (operacional).

- [ ] **Step 1: Abrir PR e revisar o diff completo**

```bash
git push -u origin feat/portal-peca-cancelada-motivo
gh pr create --fill
```
Revisar o diff. Confirmar suíte verde no CI.

- [ ] **Step 2: Rodar a migração em prod ANTES do merge/deploy do código**

No servidor: `psql` no container `raylook_raylook-postgres.1` (db `raylook`, user `raylook_owner`), colar o conteúdo de `deploy/migrations/2026-07-07-credito-cleanup.sql` **sem o COMMIT final**, inspecionar a saída do pré-check. Se vier vazio → `COMMIT;`. Se vier alguma linha → `ROLLBACK;` e parar para investigar.

- [ ] **Step 3: Merge → deploy via GitHub Actions**

Merge do PR em `main`. Aguardar o CI buildar e `docker stack deploy` (40-90s).

- [ ] **Step 4: Verificação pós-deploy**

No `raylook_raylook-postgres.1`, confirmar estado limpo:
```sql
SELECT COUNT(*) FROM creditos WHERE tipo='debit' AND status='pending';   -- espera 0
SELECT cliente_id,
       SUM(CASE WHEN tipo='credit' THEN valor ELSE -valor END)
         FILTER (WHERE status='confirmed') AS saldo
FROM creditos
GROUP BY cliente_id
HAVING SUM(CASE WHEN tipo='credit' THEN valor ELSE -valor END)
         FILTER (WHERE status='confirmed') < 0;                           -- espera 0 linhas
```
E no portal (sandbox de um cliente real com crédito, ou preview): gerar PIX de 2 ordens e confirmar que ambas ficam pagáveis.

- [ ] **Step 5: Atualizar a memória do projeto**

Marcar em `project_credito_manual_quebra_pagamento.md` que o modelo de reserva foi implementado (data, PR) para não reinvestigar.

---

## Notas de execução

- **Ordem crítica:** Task 5 (migração) roda em prod **antes** do deploy do código das Tasks 1-4. Se o código subir antes da limpeza, os saldos com órfãs vão a negativo (protegidos pelo clamp da Task 2 contra cobrança a mais, mas ainda assim estado sujo). O clamp é rede de segurança, não substitui a migração.
- **Reversível:** cada task é um commit isolado; a migração é `BEGIN;…COMMIT;` com pré-check e `ROLLBACK` fácil.
