# Prune de `combined_pix_*` no asaas_sync — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fazer o `_sync_combined_pix` pular por status local os combinados já resolvidos (sem bater no Asaas) e deletar o state ao resolver, eliminando os ~440 GETs inúteis por ciclo que bloqueiam a conta Asaas (429) e travam o pagamento do cliente.

**Architecture:** Uma única função (`app/services/asaas_sync_service.py::_sync_combined_pix`) ganha um pré-filtro: antes do loop, carrega em lote o `status` de todos os `pagamento_ids` referenciados; combinados cujos pagamentos já estão todos `paid` são confirmados (`confirm_debit`, idempotente, pra não orfanar débito pending) e deletados **sem GET**; os demais seguem a consulta ao Asaas como hoje, e agora também são deletados quando confirmados pagos.

**Tech Stack:** Python 3.11+, asyncio, pytest (`tests/unit/`), fakes em `tests/_helpers/fake_supabase.py`. Backend real = Postgres via PostgREST (`SupabaseRestClient`).

## Global Constraints

- Só alterar `_sync_combined_pix` e adicionar 1 helper no mesmo módulo. Não tocar no Caminho 1 (individuais), throttle, supersede, nem no schema.
- "Resolvido localmente" = **todo** `pagamento_id` presente na tabela **e** com `status == "paid"`. `pagamento_id` ausente/sumido **não** conta como resolvido (cai na consulta ao Asaas).
- Antes de deletar um state resolvido, chamar `credit_service.confirm_debit(asaas_payment_id=asaas_id)`; se essa chamada lançar, **não deletar** (tenta de novo no próximo ciclo) — nunca orfanar débito pending.
- Assinatura `_sync_combined_pix(sb, asaas) -> int` preservada; retorno segue contando só pagamentos individuais **novos** marcados `paid`.
- `ASAAS_PAID_STATUSES = {"RECEIVED", "CONFIRMED", "RECEIVED_IN_CASH"}` (já existe).
- Testes existentes em `tests/unit/test_asaas_sync_service.py` devem continuar passando (regressão).

---

### Task 1: Pré-filtro local + prune em `_sync_combined_pix`

**Files:**
- Modify: `app/services/asaas_sync_service.py` (função `_sync_combined_pix`, ~linhas 151-226; adicionar helper `_load_pagamento_status_map` acima dela)
- Test: `tests/unit/test_asaas_sync_service.py`

**Interfaces:**
- Consumes: `sb` (`SupabaseRestClient`/`FakeSupabaseClient`) com `select_all(table, columns, filters)`, `select(...)`, `update(...)`, `delete(table, filters)`; `asaas.get_payment(asaas_id) -> dict`; `credit_service.confirm_debit(*, asaas_payment_id=...)`; `_normalize_asaas_paid_at(dict) -> str`; `ASAAS_PAID_STATUSES`.
- Produces: `_load_pagamento_status_map(sb, ids) -> dict[str, str|None]` (mapa `pagamento_id -> status`, em chunks); `_sync_combined_pix(sb, asaas) -> int` (mesmo contrato de hoje).

- [ ] **Step 1: Escrever teste que falha — prune de state todo-pago sem GET**

Adicionar em `tests/unit/test_asaas_sync_service.py` (seção `_sync_combined_pix`):

```python
@pytest.mark.asyncio
async def test_sync_combined_pruna_state_todo_pago_sem_get(monkeypatch):
    """Combinado com TODOS os pagamentos já paid: não bate no Asaas, confirma
    débito (idempotente) e deleta o state."""
    fake_sb = FakeSupabaseClientExt({
        "pagamentos": [
            {"id": "p1", "status": "paid"},
            {"id": "p2", "status": "paid"},
        ],
        "app_runtime_state": [
            {"key": "combined_pix_combo-pago",
             "payload_json": {"pagamento_ids": ["p1", "p2"]}},
        ],
    })
    asaas = _fake_asaas({})

    confirmed = []
    import app.services.credit_service as credit_service
    monkeypatch.setattr(credit_service, "confirm_debit", lambda **kw: confirmed.append(kw))

    result = await svc._sync_combined_pix(fake_sb, asaas)

    assert result == 0
    asaas.get_payment.assert_not_called()
    assert confirmed == [{"asaas_payment_id": "combo-pago"}]
    assert fake_sb.tables["app_runtime_state"] == []
```

- [ ] **Step 2: Rodar e confirmar que falha**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_asaas_sync_service.py::test_sync_combined_pruna_state_todo_pago_sem_get -v`
Expected: FAIL — hoje `get_payment` É chamado e o state não é deletado (`assert_not_called` falha / `app_runtime_state` não vazio).

- [ ] **Step 3: Escrever teste que falha — deleta state após Asaas confirmar pago**

```python
@pytest.mark.asyncio
async def test_sync_combined_deleta_state_apos_asaas_paid(monkeypatch):
    """Pendente local + Asaas pago: propaga, confirma e deleta o state."""
    fake_sb = FakeSupabaseClientExt({
        "pagamentos": [{"id": "p1", "status": "created"}],
        "app_runtime_state": [
            {"key": "combined_pix_combo-novo",
             "payload_json": {"pagamento_ids": ["p1"]}},
        ],
    })
    asaas = _fake_asaas(
        statuses={},
        payments={"combo-novo": {"status": "RECEIVED", "confirmedDate": "2026-05-09"}},
    )

    import app.services.credit_service as credit_service
    monkeypatch.setattr(credit_service, "confirm_debit", lambda **kw: None)

    result = await svc._sync_combined_pix(fake_sb, asaas)

    assert result == 1
    assert fake_sb.tables["pagamentos"][0]["status"] == "paid"
    assert fake_sb.tables["app_runtime_state"] == []
```

- [ ] **Step 4: Escrever teste que falha — mantém state quando Asaas não-pago**

```python
@pytest.mark.asyncio
async def test_sync_combined_mantem_state_se_nao_pago():
    """Pendente local + Asaas não-pago: mantém o state (cliente não pagou)."""
    fake_sb = FakeSupabaseClientExt({
        "pagamentos": [{"id": "p1", "status": "created"}],
        "app_runtime_state": [
            {"key": "combined_pix_combo-pend",
             "payload_json": {"pagamento_ids": ["p1"]}},
        ],
    })
    asaas = _fake_asaas(statuses={}, payments={"combo-pend": {"status": "PENDING"}})

    result = await svc._sync_combined_pix(fake_sb, asaas)

    assert result == 0
    assert len(fake_sb.tables["app_runtime_state"]) == 1
```

- [ ] **Step 5: Rodar os 3 novos testes e confirmar que falham**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_asaas_sync_service.py -k "pruna_state_todo_pago or deleta_state_apos_asaas_paid or mantem_state_se_nao_pago" -v`
Expected: os 2 primeiros FALHAM (sem delete hoje); `mantem_state_se_nao_pago` pode passar por acaso (hoje já não deleta) — tudo bem, serve de guarda de regressão.

- [ ] **Step 6: Implementar o helper + refatorar `_sync_combined_pix`**

No `app/services/asaas_sync_service.py`, adicionar o helper logo antes de `_sync_combined_pix`:

```python
def _load_pagamento_status_map(sb, ids) -> dict:
    """Carrega `status` dos pagamentos referenciados, em chunks p/ não estourar a URL."""
    unique = list({str(i) for i in ids if i})
    status_map: dict = {}
    CHUNK = 100
    for i in range(0, len(unique), CHUNK):
        chunk = unique[i:i + CHUNK]
        rows = sb.select_all(
            "pagamentos",
            columns="id,status",
            filters=[("id", "in", chunk)],
        ) or []
        for r in rows:
            status_map[str(r.get("id"))] = r.get("status")
    return status_map
```

Substituir o corpo de `_sync_combined_pix` (da linha `states = sb.select_all(...)` até o `return updated`) por:

```python
    states = sb.select_all(
        "app_runtime_state",
        columns="key,payload_json",
        filters=[("key", "like", "combined_pix_%")],
    )
    if not states:
        return 0

    # Pré-carrega status locais dos pagamentos referenciados (1 lote, chunked)
    # para prunar combinados já resolvidos SEM bater no Asaas — é o que corta
    # o burst de GETs que bloqueia a conta (429).
    all_ids: list = []
    for state in states:
        payload = state.get("payload_json") or {}
        all_ids.extend(payload.get("pagamento_ids") or [])
    status_map = _load_pagamento_status_map(sb, all_ids)

    from app.services import credit_service

    updated = 0
    pruned = 0
    checked = 0
    for state in states:
        key = state.get("key") or ""
        asaas_id = key.replace("combined_pix_", "", 1)
        payload = state.get("payload_json") or {}
        pag_ids = payload.get("pagamento_ids") or []
        if not asaas_id or not pag_ids:
            continue

        # Resolvido localmente: todos os pagamentos referenciados já estão paid.
        # Confirma um eventual débito pending órfão (idempotente) e apaga o
        # state — sem GET. Se o confirm falhar, não apaga: tenta no próximo ciclo.
        if all(status_map.get(str(pid)) == "paid" for pid in pag_ids):
            try:
                credit_service.confirm_debit(asaas_payment_id=asaas_id)
            except Exception as exc:
                logger.warning(
                    "asaas_sync: falha ao confirmar débito ao prunar combinado %s: %s",
                    asaas_id, exc,
                )
                continue
            sb.delete("app_runtime_state", filters=[("key", "eq", key)])
            pruned += 1
            continue

        # Tem pendente local → consulta o Asaas (como antes).
        checked += 1
        try:
            payment = await asyncio.to_thread(asaas.get_payment, asaas_id)
        except Exception as exc:
            logger.warning("asaas_sync: falha ao consultar combinado %s: %s", asaas_id, exc)
            continue

        status = str(payment.get("status") or "").upper()
        if status not in ASAAS_PAID_STATUSES:
            continue

        paid_at = _normalize_asaas_paid_at(payment)
        for pag_id in pag_ids:
            try:
                row = sb.select(
                    "pagamentos",
                    columns="id,status",
                    filters=[("id", "eq", pag_id)],
                    limit=1,
                )
                if not isinstance(row, list) or not row:
                    continue
                if str(row[0].get("status")) == "paid":
                    continue
                sb.update(
                    "pagamentos",
                    {"status": "paid", "paid_at": paid_at},
                    filters=[("id", "eq", pag_id)],
                    returning="minimal",
                )
                updated += 1
                logger.info(
                    "asaas_sync: pagamento individual %s marcado como paid (combinado %s)",
                    pag_id, asaas_id,
                )
            except Exception as exc:
                logger.warning(
                    "asaas_sync: falha ao marcar %s como paid (combinado %s): %s",
                    pag_id, asaas_id, exc,
                )

        # Confirma o débito de crédito e, se ok, prune o state (resolvido).
        try:
            credit_service.confirm_debit(asaas_payment_id=asaas_id)
        except Exception as exc:
            logger.warning(
                "asaas_sync: falha ao confirmar débito de crédito (combinado %s): %s",
                asaas_id, exc,
            )
        else:
            sb.delete("app_runtime_state", filters=[("key", "eq", key)])
            pruned += 1

    logger.info(
        "asaas_sync: combinados — %d prunados, %d consultados no Asaas, %d pagamentos marcados paid",
        pruned, checked, updated,
    )
    return updated
```

Remover a linha antiga `logger.info("asaas_sync: verificando %d PIX combinados no Asaas", len(states))` (o resumo do fim a substitui).

- [ ] **Step 7: Rodar os 3 novos testes e confirmar que passam**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_asaas_sync_service.py -k "pruna_state_todo_pago or deleta_state_apos_asaas_paid or mantem_state_se_nao_pago" -v`
Expected: PASS (3 passed).

- [ ] **Step 8: Rodar o arquivo inteiro (regressão dos testes existentes)**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/test_asaas_sync_service.py -v`
Expected: PASS — todos, incluindo `test_sync_combined_marca_pagamentos_individuais`, `test_sync_combined_pula_pagamentos_ja_paid`, `test_sync_combined_pula_state_sem_pag_ids`, `test_sync_combined_continua_apos_falha_http`, `test_combined_paid_confirma_debito_uma_vez`, `test_combined_pending_nao_confirma_debito`.

- [ ] **Step 9: Rodar a suíte unit completa (não quebrou nada fora do módulo)**

Run: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/ -q`
Expected: PASS (mesma contagem de antes + 3 novos).

- [ ] **Step 10: Commit**

```bash
git add app/services/asaas_sync_service.py tests/unit/test_asaas_sync_service.py
git commit -m "fix(asaas-sync): prune combined_pix resolvidos + pré-filtro local (corta 429)

_sync_combined_pix relia todos os combined_pix a cada ciclo (445 GETs, 440
de pedidos já pagos), saturando o Asaas e disparando bloqueio 429 que travava
a geração de PIX do cliente. Agora carrega status local em lote, prune sem GET
os já-pagos (confirm_debit antes de deletar p/ não orfanar débito pending) e
deleta o state ao confirmar pago. 1º ciclo: 445 -> ~5 GETs.

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Verificação final e deploy (fora das tasks)

- **Type-check (se configurado):** `mypy app/services/asaas_sync_service.py` — sem novos erros.
- **Deploy:** merge da branch `fix/asaas-combined-pix-prune` → `main` via PR. O push em `main` dispara o CI (GitHub Actions → `docker stack deploy`). Confirmar com o usuário antes de abrir/mergear o PR.
- **Pós-deploy (readonly, opcional):** no 1º ciclo do sync (~10 min), esperar nos logs `asaas_sync: combinados — 440 prunados, ~5 consultados no Asaas, ...` e `select count(*) from app_runtime_state where key like 'combined_pix_%'` cair de 445 pra ~5. Sumiço das rajadas de `429 "acesso temporariamente bloqueado"`.

## Self-review (feito)

- **Cobertura do spec:** pré-filtro local (Step 6 helper + loop), prune sem GET dos já-pagos (branch "resolvido localmente"), `confirm_debit` antes do delete (caso de borda), delete após Asaas-pago, manter quando não-pago, contrato preservado — todos com task/step. ✓
- **Placeholders:** nenhum; todo passo tem código/comando/expected concretos. ✓
- **Consistência de tipos:** `_load_pagamento_status_map(sb, ids) -> dict`, `_sync_combined_pix(sb, asaas) -> int`; nomes de tabela/coluna (`app_runtime_state`, `pagamentos`, `key`, `status`, `payload_json`, `pagamento_ids`) batem com o código atual e o fake. ✓
