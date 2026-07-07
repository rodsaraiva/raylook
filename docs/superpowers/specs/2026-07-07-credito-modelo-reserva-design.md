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

### 3.3 Substituir o cascade por exclusão **por sobreposição de pedidos**
Apagar `_cancel_other_open_charges` (o cascade cego) e trocar por um helper que cancela **só as cobranças vivas cujo conjunto de pedidos se sobrepõe** ao da cobrança que está sendo gerada — do mesmo cliente. Regra única e simétrica:

> Ao criar a cobrança X para o conjunto de pedidos `S` (individual: `S={pedido}`; combinado: `S=`todos os pendentes), para cada cobrança viva Y do cliente com `pedidos(Y) ∩ S ≠ ∅` e `Y ≠ X`: cancelar Y no Asaas + liberar a reserva de Y (`remove_pending_debit`) + resetar/limpar o estado de Y.

Consequências:
- **Dois PIX individuais de pedidos diferentes NÃO se sobrepõem** → não se cancelam. Cliente com N ordens (Sarah 5735: 7) gera e paga todas independentemente. **Fim do "não consegue pagar".**
- **Combinado cobre todos os pendentes** → sempre sobrepõe qualquer individual e qualquer combinado anterior → gerar combinado cancela os individuais vivos e o combinado antigo (só 1 intenção de pagamento ativa por vez).
- **Gerar individual de um pedido que está num combinado vivo cancela esse combinado** (a "volta" da exclusão). Os demais pedidos do combinado voltam a ficar sem cobrança viva, mas continuam pagáveis (regeráveis no portal) — não é beco sem saída, é escolha do cliente.

Diferença crucial pro bug original: o cascade antigo cancelava **todas** as outras cobranças (inclusive de pedidos sem relação) e ainda pulava a liberação da reserva (`issubset`). Aqui o cancelamento é **escopado à sobreposição real** e **sempre** libera a reserva.

### 3.4 PIX combinado — idempotência
Além da regra 3.3, `create_combined_pix` evita recriar à toa:
1. Antes de criar, procurar combinado ativo do cliente (via `app_runtime_state` `combined_pix_%` com `cliente_id` batendo).
2. Se existe e cobre **exatamente** o mesmo conjunto de pedidos pendentes atuais → **reusar**: re-buscar o PIX no Asaas e retornar (não cria `asaas_id` novo, não cria reserva nova). Isso mata o vazamento da JANE (4 gerações → 4 reservas).
3. Senão → aplica a exclusão por sobreposição (3.3, libera o anterior) e cria o novo.

### 3.5 PIX individual
Idempotente por `pagamento_id` (`get_or_create_pix` retorna o existente; `_add_debit` retorna a reserva existente). Na 1ª geração, aplica a exclusão por sobreposição (3.3) — cancela um combinado vivo que contenha este pedido. A reserva persiste até o pagamento confirmar (`confirm_debit`).

### 3.6 Risco residual da exclusão (aceito)
A exclusão por sobreposição ainda pode cancelar uma cobrança que o cliente esteja prestes a pagar (ex.: combinado vivo aberto numa aba, e outra ação gera individual de um dos pedidos → o combinado morre). É inerente à exclusão mútua, mas agora é **disparada só por ação conflitante do próprio cliente** e **escopada à sobreposição** — muito mais estreita que o cascade antigo. Aceito. Mitigação natural: o modelo de reserva garante que, mesmo se uma liberação falhar, o saldo não dupla-aplica.

---

## 4. Ciclo de vida da reserva (contrato explícito)

Este é o ponto de maior risco da Opção 1; documentado exaustivamente.

| Evento | Ação na reserva | Exclusão por sobreposição (3.3) |
|---|---|---|
| Gera PIX individual (1ª vez, cobertura parcial) | cria `debit pending` keyed por `pagamento_id` | cancela combinado vivo que contenha este pedido |
| Gera PIX individual (cobertura 100%) | cria `debit confirmed`, marca ordem paid, sem Asaas | idem |
| Regera PIX individual (mesma ordem) | **idempotente** — retorna o existente, não cria nova reserva | não recancela nada |
| Paga PIX individual (polling `asaas_sync`/dashboard) | `confirm_debit(pagamento_id)` → pending vira confirmed | — |
| Gera PIX combinado (1ª vez) | cria `debit pending` keyed por `asaas_payment_id` + `runtime_state` | cancela individuais vivos dos pedidos cobertos |
| Regera combinado, mesmo conjunto | **reusa** — não cria nova reserva | não recancela nada |
| Regera combinado, conjunto mudou | libera o anterior (cancel Asaas + remove pending + del state), cria novo | cancela individuais vivos sobrepostos |
| Paga combinado (polling) | `confirm_debit(asaas_payment_id)` → pending vira confirmed | — |
| Combinado cobre 100% | `add_confirmed_debit`, marca ordens paid, sem Asaas | cancela individuais vivos dos pedidos cobertos |
| Dois individuais de pedidos **diferentes** | cada um sua reserva | **não** se cancelam (sem sobreposição) |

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
5. **Multi-ordem individual coexiste** — gerar PIX de 2 ordens diferentes do mesmo cliente; **ambas as cobranças ficam vivas** (não há sobreposição, nenhuma cancela a outra); crédito **não** aplicado duas vezes (saldo esgota na 1ª). Regressão Sarah (7 abertas).
6. **Combinado cancela individuais sobrepostos** — com individual vivo do pedido A, gerar combinado que inclui A → o individual de A é cancelado e sua reserva liberada.
7. **Individual cancela combinado sobreposto (a "volta")** — com combinado vivo cobrindo [A,B,C], gerar individual de A → o combinado é cancelado, reserva liberada; B e C seguem pagáveis (regeráveis).
8. **Combinado regerado, mesmo conjunto** — reusa, não duplica reserva (regressão JANE).
9. **Combinado regerado, conjunto mudou** — libera o anterior, cria novo, 1 reserva ativa.
10. **Saldo negativo → clamp** — com dado negativo forçado, cobrança = total (nunca > total) (regressão MILENA).
11. **Confirmação** — pagar PIX confirma o débito (pending→confirmed) e o saldo reflete.

UI: abrir portal no browser, gerar PIX individual e "pagar tudo", validar valores exibidos (saldo, crédito aplicado, cobrança) em sandbox.

---

## 7. Ordem de execução

1. Escrever testes (§6) — TDD, falham primeiro.
2. Implementar §3.1–3.6.
3. Rodar suíte + validar UI no browser em sandbox.
4. Migração de dados §5 em prod (`BEGIN;…COMMIT;` com pré-check).
5. Deploy via GitHub Actions (push em `main`).
6. Verificação pós-deploy: conferir saldos de MILENA/JANE/Sarah = 0 e zero pending órfão.

---

## 8. Fora de escopo

- Job de expiração de reserva (§4, limitação aceita).
- Refino da aba Créditos do admin além de `list_balances` refletir saldo disponível.
- Problema de 429 do Asaas (rastreado à parte — throttle já existe via `ASAAS_MAX_RPS`).
