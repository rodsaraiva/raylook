# Spec — Ajuste manual de crédito na aba Créditos

Data: 2026-07-03
Branch: `feat/portal-peca-cancelada-motivo` (continuação; não fazer push sem aprovação)

## Objetivo

Na aba **Créditos** (dentro do Financeiro), dar ao admin um botão para
**adicionar** e **remover** crédito de qualquer cliente manualmente, com motivo
obrigatório e trilha de auditoria. Ação restrita ao role `admin`.

## Contexto verificado

- **Tabela `creditos`** (`deploy/postgres/schema.sql:286-303`, `deploy/sqlite/schema.sql:292-310`):
  `id, cliente_id (FK NOT NULL), tipo ('credit'|'debit'), status ('pending'|'confirmed', default 'confirmed'),
  valor numeric CHECK (valor > 0), pacote_id, venda_id, pagamento_id, asaas_payment_id, descricao, created_by, created_at`.
  Convenção: **`valor` sempre positivo**; direção pelo `tipo`. Só `status='confirmed'` conta no saldo.
- **Saldo é derivado** (nunca armazenado): `saldo = Σ(credit,confirmed) − Σ(debit,confirmed)`.
  - `credit_service.get_balance(cliente_id)` (`credit_service.py:35-46`).
  - `credit_service.list_balances()` (`:60-87`) — usado pela aba; só devolve `saldo > 0`.
  - `credit_service.get_ledger(cliente_id)` (`:49-57`) — extrato.
- **`add_credit(cliente_id, valor, *, pacote_id=None, venda_id=None, descricao=None, created_by=None)`**
  (`credit_service.py:90-120`): arredonda, rejeita `≤ 0` (retorna None), dedup por `venda_id`
  se houver, insere linha `tipo='credit', status='confirmed'`. **Reusável como está** para add
  (sem `venda_id` → sempre insere).
- **Débito manual não tem helper limpo**: `_add_debit`/`_existing_debit` exigem
  `pagamento_id`/`asaas_payment_id` (`ValueError` se ambos nulos, `:123-136`). Por isso a
  remoção precisa de helper novo.
- **Endpoint atual**: só `GET /api/finance/credits?cliente_id=` (`finance.py:176-185`) →
  `{balances, ledger}`. Sem mutação.
- **Frontend read-only**: `static/js/finance.js` — `loadCredits()` (`:516-524`),
  `renderCredits()` (`:526-554`), `loadCreditsLedger()`/`renderCreditsLedger()` (`:556-587`);
  view em `templates/dashboard_v2.html:1237-1254` (`#finance-view-credits`, `#credits-table`, `#credits-ledger`).
- **Role**: `request.state.role` setado no middleware (`main.py:331,344`; `"admin"` quando auth
  desabilitado). Roles: `admin, estoque, logistica, bernardo`. Guard admin-only tem precedente
  em `dashboard.py:1101` (`if role != "admin"`). Front conhece o role via `window.currentRole`
  (setado por `dashboard_v2.js:19-29` a partir de `/api/me`).
- **Busca de clientes**: `GET /api/dashboard/clientes?q=` (sem `exclude_pacote`) devolve todos os
  clientes filtrando nome/celular — serve pra escolher qualquer cliente (inclusive saldo zero).

## Decisões

- Entrada: **botão único "Ajustar crédito"** no topo da aba → **painel inline** (toggle hidden),
  no estilo do form de add-cliente. Não usa `RaylookModal` (é do detalhe de pacote).
- **Remover** trava no saldo atual (nunca negativa).
- **Motivo obrigatório** (`descricao`) — auditoria.
- **Permissão**: só `admin`. Botão escondido pra não-admin; guard 403 no backend (defesa real).
- Typeahead do painel é **próprio e enxuto no `finance.js`** (mesmo padrão do modal, ~40 linhas),
  para não mexer no typeahead recém-validado do `modal.js`. Duplicação consciente; extração
  compartilhada fica pra um eventual 3º uso.

## Design

### 1. Service — `app/services/credit_service.py`

Novo helper (adicionar depois de `add_credit`):

```python
def remove_credit(cliente_id, valor, *, descricao=None, created_by=None):
    """Débito manual (admin) — trava no saldo atual, nunca negativa.
    Retorna a linha inserida ou None se valor inválido."""
    valor = round(float(valor or 0), 2)
    if valor <= 0:
        return None
    saldo = get_balance(cliente_id)
    if valor > saldo:
        raise ValueError(f"saldo insuficiente (disponível: {saldo:.2f})")
    row = {"cliente_id": cliente_id, "tipo": "debit", "status": "confirmed",
           "valor": valor, "descricao": descricao, "created_by": created_by,
           "created_at": _now_iso()}
    row = {k: v for k, v in row.items() if v is not None}
    return _client().insert("creditos", row)
```

(Usa os mesmos utilitários do módulo: `get_balance`, `_now_iso`, cliente REST. Ajustar o
acesso ao client REST ao padrão exato do arquivo — ver como `add_credit` obtém o client.)

### 2. Endpoint — `app/routers/finance.py`

```python
@router.post("/credits")
async def adjust_credit(request: Request, body: Dict[str, Any]) -> Dict[str, Any]:
    if getattr(request.state, "role", None) != "admin":
        raise HTTPException(403, "Apenas admin pode ajustar crédito")
    cliente_id = (body.get("cliente_id") or "").strip()
    direction = (body.get("direction") or "").strip()
    descricao = (body.get("descricao") or "").strip()
    try:
        valor = round(float(body.get("valor") or 0), 2)
    except (TypeError, ValueError):
        raise HTTPException(400, "valor inválido")
    if not cliente_id:
        raise HTTPException(400, "cliente_id é obrigatório")
    if direction not in ("add", "remove"):
        raise HTTPException(400, "direction deve ser 'add' ou 'remove'")
    if valor <= 0:
        raise HTTPException(400, "valor deve ser maior que zero")
    if not descricao:
        raise HTTPException(400, "motivo é obrigatório")
    # cliente existe?
    cli = <select clientes by id, single>   # 404 se não achar
    if not cli:
        raise HTTPException(404, "cliente não encontrado")
    if direction == "add":
        credit_service.add_credit(cliente_id, valor, descricao=descricao, created_by="admin")
    else:
        try:
            credit_service.remove_credit(cliente_id, valor, descricao=descricao, created_by="admin")
        except ValueError as e:
            raise HTTPException(400, str(e))
    return {"status": "ok", "saldo": credit_service.get_balance(cliente_id)}
```

(Ver no arquivo como obter o client REST pra checar `clientes`; seguir o padrão dos outros
routers, ex.: `SupabaseRestClient.from_settings()` como em `dashboard.py`.)

### 3. Frontend — `templates/dashboard_v2.html` + `static/js/finance.js`

**HTML** (`#finance-view-credits`, antes da `#credits-table`): botão `#credits-adjust-btn`
(inicialmente `hidden`) + painel `#credits-adjust-form` (hidden) com: busca de cliente
(`input[data-cr-search]` + `[data-cr-chip]` + `ul[data-cr-results]`), toggle direção
(add/remove — radio ou dois botões), `input[type=number][data-cr-valor]`,
`input[data-cr-motivo]`, botões Confirmar/Cancelar. Reusar classes `.rl-search*` já existentes
em `modal.css` (typeahead) pra chip/lista.

**JS** (`finance.js`):
- Em `loadCredits()` (ou init da view credits): se `window.currentRole === "admin"`, mostrar
  `#credits-adjust-btn`.
- Botão → abre o painel; foca a busca.
- Typeahead: debounce 250ms, min 2 chars → `GET /api/dashboard/clientes?q=<termo>` → lista de
  resultados; selecionar fixa `selectedClienteId` e mostra chip; × limpa. Escapar texto do
  servidor (helper de escape do finance.js ou criar um local).
- Confirmar: valida `selectedClienteId`, `valor > 0`, `motivo` não-vazio (toast de erro senão);
  `POST /api/finance/credits` com `{cliente_id, direction, valor, descricao}`; on ok → toast,
  fecha painel, `loadCredits()`, e se `state.creditsLedgerCliente === cliente_id` recarrega
  `loadCreditsLedger(cliente_id)`.
- Erros do backend (400/403/404) → toast com a mensagem.

## Testes

- **Service** (`tests/unit/test_credit_service.py`): `remove_credit` reduz saldo; rejeita `≤ 0`
  (retorna None, sem linha); `valor > saldo` levanta `ValueError` e não insere; `add_credit` já
  coberto.
- **Endpoint** (`tests/unit/test_finance_router.py`): POST add aumenta saldo; POST remove diminui;
  remove > saldo → 400; `valor ≤ 0` → 400; motivo vazio → 400; role != admin → 403; cliente
  inexistente → 404. Seguir o estilo dos testes existentes (patch de `credit_service` ou `db`
  fixture + role no `request.state`).
- **Frontend**: sem suíte de front — validação **manual no browser** (Playwright MCP) com DB
  scratch: admin adiciona crédito a cliente saldo-zero (aparece na lista), remove parte, tenta
  remover mais que o saldo (erro), motivo vazio (erro), extrato reflete as linhas.

## Fora de escopo

- Editar/apagar linhas de crédito existentes.
- Ajuste em lote.
- Saldo negativo.
- Extração de componente de typeahead compartilhado.

## Git

Commits pequenos: (a) service `remove_credit` + testes; (b) endpoint + testes; (c) HTML;
(d) JS. **Não fazer push sem aprovação.**
