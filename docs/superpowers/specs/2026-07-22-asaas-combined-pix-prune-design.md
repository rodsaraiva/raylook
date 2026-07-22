# Spec — Prune de `combined_pix_*` no asaas_sync (fim do 429 que trava pagamento)

Data: 2026-07-22
Status: aprovado (aguardando review do spec antes do plano)

## Contexto / sintoma

Cliente relatou não conseguir pagar pelo portal. Investigação readonly confirmou:
a conta Asaas é **bloqueada por rate limit** (`429 "Seu acesso foi temporariamente
bloqueado por exceder o limite de requisições"`, observado 2026-07-22 10:35 nos logs
de prod). Durante o bloqueio, `create_customer`/`create_payment_pix` do portal (que
não têm retry pra 429) falham → o router devolve **500 "Erro ao processar pagamento"**
→ cliente não gera PIX.

## Causa raiz

`app/services/asaas_sync_service.py::_sync_combined_pix` (linha ~151) roda a cada
10 min e faz `asaas.get_payment(asaas_id)` para **todos** os states
`combined_pix_*` de `app_runtime_state`, sem:

1. checar se o combinado já está resolvido localmente, e
2. nunca deletar o state depois de resolvido.

Estado de prod (2026-07-22): **445** states, dos quais **444 têm todos os
`pagamento_ids` já `paid`** — puro lixo relido. Crescem ~150/mês (mai 76, jun 148,
jul 221). Mesmo com o throttle ativo (`ASAAS_MAX_RPS` default 2 rps), 445 GETs =
~3,7 min de tráfego contínuo por ciclo → estoura o bloqueio de conta do Asaas.

O throttle (fila `_LIMITER` em `integrations/asaas/client.py`) trata só o sintoma
(pacejamento); a raiz é reler + nunca limpar os combinados resolvidos.

## Objetivo / não-objetivo

**Objetivo:** eliminar os GETs inúteis fazendo o sync (a) pular por status local
quem já está resolvido e (b) deletar o state quando resolvido. Auto-cura: o 1º
ciclo pós-deploy derruba de 445 → ~1 GET e apaga o backlog, sem DELETE manual nem
migration.

**Não-objetivo (fora de escopo desta correção):**
- Backoff/`Retry-After` no `_request` para 429 (defesa em profundidade — fica pra depois).
- Limpeza manual imediata dos 444 no banco (o próprio fix limpa no 1º ciclo).
- Prune por TTL/idade (descartado: apagaria combinado ainda pendente de cliente
  que paga devagar; não olha resolução real).
- Caminho 1 (pagamentos individuais), throttle, semântica de supersede.

## Design

Alterar **somente** `_sync_combined_pix`. Passa a receber/usar o mesmo `sb`/`asaas`
injetados de hoje (assinatura preservada).

### 1. Pré-filtro local em lote (sem Asaas)

Antes do loop, coletar todos os `pagamento_ids` referenciados por todos os states e
carregar o `status` deles do nosso Postgres numa consulta em lote (em chunks pra não
estourar o tamanho da URL do PostgREST). Montar um mapa `pagamento_id -> status`.

### 2. Decisão por state

Para cada state `combined_pix_<asaas_id>` com `pag_ids` do payload:

- **Resolvido localmente** — se todo `pag_id` está `paid` no mapa (ou não existe
  mais na tabela):
  1. `credit_service.confirm_debit(asaas_payment_id=asaas_id)` — idempotente; flipa
     um eventual débito `pending` órfão para `confirmed`. No-op quando não há pending.
  2. `delete_runtime_state(key)` (ou `sb.delete("app_runtime_state", ...)`).
  3. `continue` — **zero GET ao Asaas**. É isso que limpa os 444 no 1º ciclo.

- **Tem pendente local** — pelo menos um `pag_id` não está `paid`:
  - `asaas.get_payment(asaas_id)` (igual hoje).
  - Se Asaas reporta pago (`RECEIVED`/`CONFIRMED`/`RECEIVED_IN_CASH`): propaga
    `paid` aos individuais + `confirm_debit` (igual hoje) → **deleta o state**.
  - Se não pago: mantém o state (cliente ainda não pagou).

### Tratamento do caso de borda (débito pending órfão)

Um débito `pending` no ledger `creditos` abate o saldo (`get_balance` conta pending
E confirmed) e é apagável por `remove_pending_debit` (que o supersede chama). Se um
state "todo-pago" ainda tiver um débito `pending` (prod: 1 dos 444) e for deletado
cru, o débito fica órfão: nunca reconcilia e pode ser removido por um supersede
futuro → cliente recebe de volta crédito já gasto → saldo inflado (família do bug
"crédito manual quebra pagamento").

Por isso o ramo "resolvido localmente" chama `confirm_debit(asaas_payment_id=...)`
**antes** de deletar. `confirm_debit` é idempotente (UPDATE em `status=pending`; 0
linhas quando não há) — trata o 1 caso e é no-op nos outros 443.

## Testes (TDD, `tests/unit/test_asaas_sync_service.py`)

Usar os fakes de `sb`/`asaas` já existentes no arquivo. Casos:

1. **State todo-pago** → state deletado, `asaas.get_payment` chamado **0×**,
   `confirm_debit(asaas_payment_id=...)` chamado.
2. **State com pendente, Asaas=pago** → individuais marcados `paid`, `confirm_debit`
   chamado, state deletado.
3. **State com pendente, Asaas=não-pago** → state **mantido**, nada marcado.
4. **Idempotência do backlog**: rodar 2× — 2ª rodada não faz GET nem delete extra
   (backlog já limpo).

## Rollout / segurança

- Deploy padrão via GitHub Actions (push em `main` → CI → `docker stack deploy`).
- Reversível: mudança isolada numa função; sem migration, sem alteração de schema.
- Não apaga dado de negócio — `combined_pix_*` é mapa transitório (asaas_id → lista
  de pagamento_ids). Fonte da verdade: `pagamentos`, ledger `creditos`, Asaas.

## Riscos

- **Pré-filtro chunked**: garantir que a query em lote não estoure a URL do PostgREST
  (definir tamanho de chunk seguro no plano). Baixo — é só leitura de `status`.
- **Falso "resolvido"**: só marcamos resolvido quando o status **local** já é `paid`;
  não inferimos pago sem confirmação. Combinado pago no Asaas mas não no nosso banco
  cai no ramo "tem pendente" e é confirmado via GET, como hoje.
