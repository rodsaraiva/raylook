# Faturamento do Sistema — extrato auditável de QR codes pagos

**Data:** 2026-07-22
**Status:** design aprovado (aguardando review da spec)
**Origem:** cobrança do sistema à Raylook por QR code pago (R$ 0,99 / QR). Nasceu da investigação do crédito da SABRINA, que expôs que o `status=paid` do banco não é régua confiável (inclui marcações manuais e falsos-positivos como cobrança `OVERDUE` no Asaas).

---

## 1. Objetivo

Uma tela no dashboard admin que mostra, mês a mês, **quantos QR codes foram efetivamente pagos** (fonte de verdade = Asaas) e o quanto isso gera de cobrança do sistema (`nº QR pagos × taxa`). Precisa ser **auditável pelos dois lados** (você fecha; a Raylook confere) e produzir uma **fatura imutável** por mês.

### Decisões travadas (brainstorming)

| Tema | Decisão |
|---|---|
| **Audiência** | Ambos. Leitura = qualquer sessão autenticada; **fechar mês = admin** (mesma regra de cancel/regress). Hoje a dona e você logam como `admin`; um role read-only separado para a Raylook fica como evolução futura. |
| **Fonte / fechamento** | **Híbrido.** Mês corrente = reconciliado com o Asaas ao vivo (sob demanda, com cache curto). Mês fechado = **snapshot imutável** gravado no banco; não muda mais, mesmo com estorno posterior. |
| **Unidade cobrável** | **Por QR code pago** = 1 pagamento Asaas com status recebido (`RECEIVED`/`CONFIRMED`) = 1× a taxa. Um PIX combinado que quita vários pedidos conta como **1** (é 1 pagamento no Asaas). |
| **Taxa** | R$ 0,99, parametrizável via env `SYSTEM_BILLING_FEE_PER_QR` (default `0.99`). |
| **Layout** | A — abas (Extrato / Reconciliação / Fechamentos), dentro do grupo **Financeiro** do `dashboard_v2`. |
| **Identidade visual** | Dark glassmorphism + accent dourado (tokens de `static/dashboard/base.css`). |

### Régua de contagem (o que é "QR pago")

Fonte = **Asaas**, não o banco. Um QR conta quando, no Asaas, é `billingType=PIX` e status recebido (`RECEIVED`/`CONFIRMED`), com `paymentDate` dentro do mês. Validado em prod: junho = 1.656 QR, julho(1–22) = 1.368 QR — 100% PIX `RECEIVED`.

**Não contam:** pagamentos marcados como pagos só no banco mas sem `RECEIVED` no Asaas (ex.: SABRINA, `OVERDUE`); e pagamentos "por fora" sem QR gerado (~720/mês) — esses nem existem no Asaas.

---

## 2. Arquitetura

Três unidades novas, isoladas do resto do dashboard:

```
integrations/asaas/client.py     → + list_payments()  (paginação + throttle)
app/services/system_billing_service.py  → reconciliação, KPIs, fechamento
app/routers/billing.py           → 3 rotas HTTP
static/js/finance-billing.js     → view no dashboard (segue padrão finance.js)
templates/dashboard_v2.html      → +1 rail-step no grupo Financeiro + finance-view
deploy/{postgres,sqlite}/schema.sql + deploy/migrations/*.sql  → 2 tabelas
```

### 2.1 `AsaasClient.list_payments()`

Hoje o client só tem `get_payment(id)`. Adicionar:

```python
def list_payments(self, *, payment_date_ge=None, payment_date_le=None,
                  billing_type=None, status=None, offset=0, limit=100) -> dict
```

- GET `/v3/payments` com filtros `paymentDate[ge]`, `paymentDate[le]`, `billingType`, `status`, `offset`, `limit`.
- Respeita o throttle global existente (`_min_interval_from_env`, `ASAAS_MAX_RPS`) — **não** reintroduz o problema de 429.
- Retorna `{data, totalCount, hasMore}`. O service pagina até `hasMore=false`.
- Sob `RAYLOOK_SANDBOX=true`, retorna stub (lista vazia) — dev local não bate no Asaas.

### 2.2 `system_billing_service.py`

Fonte única de verdade da tela. Funções:

- `get_month(month: str) -> MonthBilling` — decide aberto vs fechado:
  - **fechado** (existe snapshot): lê `system_billing_closures` + `system_billing_items`.
  - **aberto**: `list_payments` do Asaas (PIX, `RECEIVED`+`CONFIRMED`, `paymentDate` no mês, paginado) → cruza com `pagamentos.provider_payment_id` para enriquecer cada linha (cliente, pedido/enquete) → calcula KPIs e divergências. Resultado cacheado em memória por ~5 min (chave = mês) para segurar refresh sem rebater no Asaas.
- `get_reconciliation(month)` — duas listas:
  1. **banco paid × Asaas não-recebido**: `pagamentos` com `status=paid`, `provider_payment_id` presente, cujo pagamento no Asaas **não** está `RECEIVED`/`CONFIRMED` no mês. (o caso SABRINA)
  2. **Asaas RECEIVED sem vínculo no banco**: `provider_payment_id` do Asaas sem `pagamentos` correspondente.
- `close_month(month, by)` — congela: grava `system_billing_closures` (agregados) + `system_billing_items` (uma linha por QR). Idempotente: relançar em mês já fechado → erro 409.
- `fee_per_qr()` — lê env, default 0.99.

**Modelo de retorno (`MonthBilling`):**
```
{ month, status: "open"|"closed",
  qr_count, fee_per_qr, total_amount,
  items: [{ paid_at, asaas_payment_id, value, cliente_nome, pedido_desc }],
  reconciliation: { paid_not_received: [...], received_no_link: [...] },
  closures: [{ month, qr_count, total_amount, closed_at, closed_by }] }
```

### 2.3 Rotas (`app/routers/billing.py`, prefix `/api/dashboard/system-billing`)

| Método | Rota | Auth | Função |
|---|---|---|---|
| GET | `?month=YYYY-MM` | sessão | extrato do mês (aberto ao vivo / fechado do snapshot) + reconciliação + lista de fechamentos |
| POST | `/close?month=YYYY-MM` | **admin** | congela o snapshot. 409 se já fechado; 400 se mês corrente ainda não terminou (permitido via `?force=true`) |
| GET | `/export?month=YYYY-MM` | sessão | CSV das linhas (uma por QR): data, asaas_id, valor, cliente, pedido, taxa |

### 2.4 Frontend

- **Sidebar** (`dashboard_v2.html`, grupo `#fin-group`): 4º `rail-step` com `data-fin-view="billing"`, label "Sistema" / sub "faturamento", contador = QR pagos do mês corrente.
- **View** `#finance-view-billing`: topo com seletor de mês + badge status + botão "Fechar mês" (visível só p/ admin); linha de KPIs (`.finance-kpis`/`.fin-kpi` reusados) = **QR pagos** · **A cobrar** · **Divergências**; abas Extrato / Reconciliação / Fechamentos; tabela + rodapé com total e Exportar CSV.
- **JS** `finance-billing.js`: mesmo padrão de `finance.js` (fetch → render KPIs → render tabela → troca de aba). Sem framework.
- **Estilo**: tokens de `base.css` (`--card-bg`, `--card-border`, `--accent`, `--success`, `--danger`, `--warning`). Mockup de referência (identidade correta): `static/ui-mockups/extrato-1.html`.

---

## 3. Dados / migrations

Duas tabelas novas (isoladas; não tocam schema existente). Migration em `BEGIN; … COMMIT;` com pré-check, espelhada em Postgres e SQLite.

```sql
CREATE TABLE system_billing_closures (
  month        text PRIMARY KEY,          -- 'YYYY-MM'
  qr_count     integer NOT NULL,
  fee_per_qr   numeric NOT NULL,
  total_amount numeric NOT NULL,
  closed_at    timestamptz NOT NULL,
  closed_by    text NOT NULL,
  generated_at timestamptz NOT NULL       -- quando o snapshot foi calculado
);

CREATE TABLE system_billing_items (
  id            text PRIMARY KEY DEFAULT gen_random_uuid()::text,
  closure_month text NOT NULL REFERENCES system_billing_closures(month),
  asaas_payment_id text NOT NULL,
  paid_date     timestamptz NOT NULL,
  value         numeric NOT NULL,
  cliente_nome  text,
  pedido_desc   text
);
CREATE INDEX system_billing_items_month_idx ON system_billing_items(closure_month);
```

O snapshot congela o essencial da fatura; a reconciliação **não** é snapshotada (é sempre "estado atual", relevante só no mês aberto).

---

## 4. Error handling

- **Asaas 429 / timeout / fora do ar:** a tela do mês aberto mostra aviso claro ("não foi possível reconciliar com o Asaas agora — tente novamente") e **não** inventa número nem cai pro banco. Retry manual. O throttle já previne o 429 auto-infligido.
- **Fechar mês já fechado:** 409, mensagem "mês já fechado em <data> por <quem>".
- **Fechar mês corrente (ainda não terminou):** bloqueia por padrão; libera com confirmação (`force=true`), já que o parcial é legítimo se você quiser antecipar.
- **Mês sem pagamentos:** KPIs zerados, tabela vazia com empty-state.

---

## 5. Testing

Integração com SQLite real (sem mock de DB — convenção do projeto); Asaas via stub de `list_payments`.

- **Reconciliação:** QR pago com vínculo entra no extrato; `paid` no banco sem `RECEIVED` no Asaas → só reconciliação, **fora** da cobrança (regressão do caso SABRINA); `RECEIVED` sem vínculo → reconciliação "revisar".
- **Contagem:** total = `qr_count × fee`; PIX combinado (1 pagamento Asaas cobrindo N pedidos) conta como 1.
- **Fechamento:** grava snapshot; releitura do mês fechado vem do snapshot (não rebate no Asaas); 2º `close` → 409; snapshot imutável mesmo se o Asaas mudar depois.
- **Paginação:** `list_payments` agrega todas as páginas (>100 itens).

---

## 6. Fora de escopo (YAGNI)

- Role read-only dedicado para a Raylook (hoje ambos são `admin`; o snapshot já protege a fatura).
- Emissão fiscal / integração contábil / cobrança automática da taxa.
- Faturamento retroativo antes de existirem dados confiáveis no Asaas.
- Snapshot da aba de reconciliação.
