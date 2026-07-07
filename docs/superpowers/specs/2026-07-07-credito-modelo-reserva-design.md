# Crédito: modelo de reserva (fim do "não consegue pagar")

**Data:** 2026-07-07
**Autor:** investigação a pedido da dona Raylook ("qd gero crédito manual algumas não conseguem pagar")
**Status:** design aprovado, aguardando revisão do spec

---

## 1. Problema

Quando um cliente tem crédito e gera PIX, alguns não conseguem pagar. Investigação readonly em produção (2026-07-07) achou **duas falhas de raiz no ledger de créditos**, ambas só disparam quando `credito_aplicado > 0` — antes a tabela `creditos` vivia vazia, por isso o problema "começou" com o uso de crédito manual/cancelamento.

### Falha 1 — cascade cancela cobranças vivas
`app/services/portal_service.py` chama `_cancel_other_open_charges()` sempre que crédito é aplicado (`get_or_create_pix:609`, `create_combined_pix:845`). A função **cancela no Asaas a cobrança de TODAS as outras ordens abertas** do cliente. Cliente com várias ordens abertas (Sarah 5735: 7 abertas) só consegue manter UMA cobrança viva; qualquer QR/link salvo das outras já foi cancelado → pagamento rejeitado. Pior: o guard `if pag_ids.issubset(keep): continue` (`portal_service.py:802`) faz o cascade **pular** a limpeza da reserva quando o cliente regera o PIX pros mesmos pedidos.

### Falha 2 — reserva (pending) invisível no saldo
`credit_service.get_balance` (`credit_service.py:35`) só soma `status='confirmed'`. A reserva de crédito é `pending` → não abate saldo. Consequências:
- **Re-aplicação:** cada re-geração do PIX combinado (cada `asaas_id` novo) cria uma reserva nova sem remover a anterior. JANE 8966 gerou 4× em 5 min → 3 reservas órfãs de 184.
- **Saldo negativo:** se o admin dá débito manual ("PAGOU DIRETO PELO MP") enquanto há reserva pending, e a reserva depois confirma → débito duplo. MILENA 6005 ficou em **−138**. Saldo negativo faz `_apply_credit` calcular `cobranca = total − (−138) = total + 138` → cliente **cobrado a mais** que a ordem.

### Evidência em prod
- MILENA 6005: saldo −138 (credit 138 → "Crédito aplicado" 138 → "PAGOU DIRETO PELO MP" 138). Ordem de R$204 paga via Asaas.
- 8 reservas pending órfãs, total **R$1.654**, todas de clientes que já consumiram o crédito uma vez (saldo confirmado 0):

  | Cliente | Crédito | Pending órfã | Débito confirmado | Saldo |
  |---|---|---|---|---|
  | JANE 8966 | +184 | 184 ×3 | −184 | 0 |
  | Kiki 4144 | +88 | 88 ×1 | −88 | 0 |
  | Sarah 5735 | +273 | 273 ×2 | −273 | 0 |
  | Su 5768 | +138 | 138 ×1 | −138 | 0 |
  | Raylook 5793 | +330 | 330 ×1 | −330 | 0 |

---

## 2. Princípio da solução

**O saldo é a única fonte de verdade. A reserva (pending) abate do saldo no instante em que o crédito é aplicado.** Com isso, dupla aplicação e saldo negativo ficam impossíveis por construção — sem precisar cancelar cobrança de ninguém. O cascade deixa de existir.

Modelo de saldo:

```
saldo_disponível = SUM(credit confirmed)
                 − SUM(debit confirmed)
                 − SUM(debit pending)
```

---

## 3. Mudanças de código

### 3.1 `credit_service.get_balance` — descontar reservas
`get_balance` passa a subtrair também os débitos `pending`, não só os `confirmed`. Fica a fonte única de "quanto de crédito o cliente ainda tem livre".

- `list_balances` (aba Créditos do admin) segue o mesmo modelo, para o admin ver o saldo **disponível** (já descontadas as reservas ativas).
- Sinal: hoje há duas leituras — confirmed-only (saldo) e a soma real. Unificar em `get_balance` e reusar em todos os call sites.

### 3.2 `_apply_credit` — clamp de segurança
`aplicado = round(min(max(saldo, 0.0), total), 2)`. Cinto de segurança: mesmo que algum dado fique negativo no futuro, o cliente **nunca** é cobrado a mais que o total da ordem.

### 3.3 Remover `_cancel_other_open_charges` inteiro
Apagar a função e as duas chamadas (`get_or_create_pix:609`, `create_combined_pix:845`). Gerar PIX de uma ordem deixa de afetar as outras. Cliente com N ordens abertas paga todas, em qualquer ordem.

### 3.4 PIX combinado — no máximo 1 ativo por cliente
`create_combined_pix` passa a garantir idempotência/serialização **só do próprio combinado do cliente** (não toca em cobrança individual):

1. Antes de criar, procurar combinado ativo do cliente (via `app_runtime_state` `combined_pix_%` com `cliente_id` batendo).
2. Se existe e cobre **exatamente** o mesmo conjunto de pedidos pendentes atuais → **reusar**: re-buscar o PIX no Asaas e retornar (não cria `asaas_id` novo, não cria reserva nova).
3. Se existe mas o conjunto mudou (ou não existe) → **liberar o anterior** (cancelar no Asaas + `remove_pending_debit(asaas_payment_id=…)` + apagar o `runtime_state`) e criar o novo.

Isso mata o vazamento da JANE sem o bug do `issubset` e sem cancelamento agressivo.

### 3.5 PIX individual — sem mudança de lógica
Já é idempotente por `pagamento_id` (`get_or_create_pix` retorna o existente; `_add_debit` retorna a reserva existente). A reserva persiste até o pagamento confirmar (`confirm_debit`) — comportamento correto no modelo de reserva.

### 3.6 Tradeoff assumido (aprovado)
Não cancelamos cobrança individual ao gerar combinado. No pior caso o cliente paga o individual **e** o combinado da mesma ordem → paga a mais, o que vira crédito (recuperável). Preferimos esse risco raro a manter cancelamento agressivo, que é a causa do problema atual.

*Opcional (nice-to-have, seguro):* ao confirmar um pagamento (`asaas_sync`), cancelar cobranças-irmãs ainda vivas dos mesmos pedidos. É limpeza no confirm, não na geração — não corre risco de matar cobrança de quem está pagando. **Fora do escopo mínimo**; avaliar depois.

---

## 4. Ciclo de vida da reserva (contrato explícito)

Este é o ponto de maior risco da Opção 1; documentado exaustivamente.

| Evento | Ação na reserva |
|---|---|
| Gera PIX individual (1ª vez, cobertura parcial) | cria `debit pending` keyed por `pagamento_id` |
| Gera PIX individual (cobertura 100%) | cria `debit confirmed`, marca ordem paid, sem Asaas |
| Regera PIX individual (mesma ordem) | **idempotente** — retorna o existente, não cria nova reserva |
| Paga PIX individual (polling `asaas_sync`/dashboard) | `confirm_debit(pagamento_id)` → pending vira confirmed |
| Gera PIX combinado (1ª vez) | cria `debit pending` keyed por `asaas_payment_id` + `runtime_state` |
| Regera combinado, mesmo conjunto | **reusa** — não cria nova reserva |
| Regera combinado, conjunto mudou | libera o anterior (cancel Asaas + remove pending + del state), cria novo |
| Paga combinado (polling) | `confirm_debit(asaas_payment_id)` → pending vira confirmed |
| Combinado cobre 100% | `add_confirmed_debit`, marca ordens paid, sem Asaas |

**Invariante:** para um cliente, a soma de `pending + confirmed` de débitos nunca ultrapassa a soma de créditos confirmados — porque toda aplicação passa por `get_balance` (que já desconta pending) via `_apply_credit`.

**Limitação conhecida (aceita):** não há job de expiração de reserva. Uma reserva individual de PIX abandonado persiste (corretamente, o crédito fica comprometido com aquela ordem) até o cliente pagar aquela ordem ou o admin cancelá-la. Reserva de combinado abandonado é liberada na próxima geração de combinado do cliente (item 3.4). Sem job novo neste escopo.

---

## 5. Migração de dados (one-off)

### 5.0 Auditoria de segurança — nenhum dinheiro perdido (2026-07-07)
Antes de aprovar a limpeza, auditamos toda a base: para cada cliente, `SUM(debit confirmed) − SUM(credit confirmed)` (o `excesso`). Se algum crédito tivesse virado desconto real mais de uma vez, o `excesso` seria positivo → prejuízo.

Resultado (39 clientes com crédito):
- **38 clientes com `excesso ≤ 0`** — crédito consumido no máximo uma vez (`0`) ou ainda com saldo a favor (Kionystore −120, Luiza 1062 −36, Leidy 5530 −18). **Zero prejuízo pra Raylook.**
- **1 exceção — MILENA 6005, `excesso = +138`** — é o sentido OPOSTO de prejuízo: o crédito foi debitado 2× **contra ela** (saldo −138), erro a favor da Raylook. A migração corrige devolvendo pra 0.

Motivo de a dupla aplicação nunca ter virado dinheiro: o bug só duplicava reservas `pending` (JANE 3×, Sarah 2×); `confirm_debit` confirma **uma** por crédito (a do PIX efetivamente pago) e `asaas_sync` pula pedido já pago. As reservas duplicadas nunca tocaram em dinheiro.

**Verificação adicional das órfãs:** todos os pedidos cobertos pelas 6 reservas combinadas órfãs estão `paid`; a órfã individual (Raylook 5793) aponta pra cobrança `cancelled`. Nenhuma está ligada a cobrança viva e não paga → apagar não deixa nada a coletar.

### 5.1 Execução
Rodar **antes** de subir o item 3.1 (senão as reservas órfãs passam a comer saldo legítimo). Em `BEGIN; … COMMIT;` com pré-checagem. Raylook é isolado (não usa `alana_staging`); validar os `SELECT` de conferência dentro da transação e só dar `COMMIT` se o pré-check zerar.

1. **Apagar as 8 reservas pending órfãs** (enumeradas por id/asaas_id na §1). Pré-check: confirmar que cada cliente tem saldo confirmado 0 e um débito confirmado correspondente antes de apagar.
2. **MILENA 6005:** remover o débito manual `PAGOU DIRETO PELO MP` (138) → saldo −138 → 0. (O crédito já foi consumido pelo débito "Crédito aplicado" da ordem de R$204, que está paga.)

Pré-check sugerido (roda dentro do `BEGIN`):
```sql
-- deve retornar 0 clientes com saldo < 0 e 0 pending após o cleanup
SELECT cliente_id,
       SUM(CASE WHEN tipo='credit' THEN valor ELSE -valor END) FILTER (WHERE status='confirmed') saldo,
       COUNT(*) FILTER (WHERE status='pending') pend
FROM creditos GROUP BY cliente_id
HAVING SUM(CASE WHEN tipo='credit' THEN valor ELSE -valor END) FILTER (WHERE status='confirmed') < 0
    OR COUNT(*) FILTER (WHERE status='pending') > 0;
```
Rollback trivial (`ROLLBACK;`) se o pré-check não zerar.

---

## 6. Testes (integração > mock, SQLite real)

`DASHBOARD_AUTH_DISABLED=true pytest tests/unit/ -v`, `RAYLOOK_SANDBOX=true` para Asaas stub.

Casos obrigatórios (cada um é um caminho de liberação/aplicação):

1. **Saldo com pending** — `get_balance` desconta reserva pending.
2. **Cobertura parcial individual** — reserva pending criada, cobrança = total − crédito.
3. **Cobertura 100% individual** — débito confirmed, ordem paid, sem Asaas.
4. **Regerar individual** — idempotente, não duplica reserva.
5. **Multi-ordem sem cascade** — gerar PIX de 2 ordens do mesmo cliente com crédito; ambas as cobranças vivas; crédito **não** aplicado duas vezes (saldo esgota na 1ª).
6. **Combinado regerado, mesmo conjunto** — reusa, não duplica reserva (regressão JANE).
7. **Combinado regerado, conjunto mudou** — libera o anterior, cria novo, 1 reserva ativa.
8. **Saldo negativo → clamp** — com dado negativo forçado, cobrança = total (nunca > total) (regressão MILENA).
9. **Confirmação** — pagar PIX confirma o débito (pending→confirmed) e o saldo reflete.

UI: abrir portal no browser, gerar PIX individual e "pagar tudo", validar valores exibidos (saldo, crédito aplicado, cobrança) em sandbox.

---

## 7. Ordem de execução

1. Escrever testes (§6) — TDD, falham primeiro.
2. Implementar §3.1–3.5.
3. Rodar suíte + validar UI no browser em sandbox.
4. Migração de dados §5 em prod (`BEGIN;…COMMIT;` com pré-check).
5. Deploy via GitHub Actions (push em `main`).
6. Verificação pós-deploy: conferir saldos de MILENA/JANE/Sarah = 0 e zero pending órfão.

---

## 8. Fora de escopo

- Job de expiração de reserva (§4, limitação aceita).
- Cancelar cobranças-irmãs no confirm (§3.6 opcional).
- Refino da aba Créditos do admin além de `list_balances` refletir saldo disponível.
- Problema de 429 do Asaas (rastreado à parte — throttle já existe via `ASAAS_MAX_RPS`).
