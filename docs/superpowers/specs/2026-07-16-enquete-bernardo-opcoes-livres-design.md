# Design — Enquetes Bernardo sem restrição de opções

**Data:** 2026-07-16
**Status:** aprovado (aguardando plano de implementação)

## Problema

Todo poll do WhatsApp que chega tem suas opções parseadas, e cada opção só
vira `enquete_alternativa` (e cada voto só é contabilizado) se a quantidade
estiver em `ALLOWED_QTY = {3,4,6,8,9,12,16,20,24}` — os combos que somam 24 no
subset-sum. Opções como 5, 10, 15, 25 são descartadas.

As enquetes da **sessão Bernardo** (modo acúmulo) não usam subset-sum 24 —
elas somam votos livremente até o botão "fechar pacote". Portanto a restrição
`ALLOWED_QTY` não faz sentido nelas, mas hoje ainda é aplicada, jogando fora
opções e votos válidos (ex.: múltiplos de 5).

## Objetivo

- **Enquetes Bernardo** (título contém "Bernardo", `mode == "accumulate"`):
  aceitar **qualquer opção com qty > 0**, sem restrição.
- **Enquetes gerais**: manter `ALLOWED_QTY` + subset-sum 24 **exatamente** como
  hoje (comportamento byte-idêntico).

Fora de escopo: mudar o alvo de fechamento das gerais, criar novas sessões,
alterar UI do dashboard/portal.

## Contexto do código

A restrição está enterrada no **parser puro** (`app/services/whatsapp_domain_service.py`),
que roda **antes** de sabermos o título da enquete:

- `_qty(value)` (L92) e `_qty_from_text(value)` (L100): clampam pra 0 se a qty
  não está em `ALLOWED_QTY`.
- `_normalize_options(options)` (L142): só mantém opção com `qty in ALLOWED_QTY`.
- Parse de voto — WHAPI (L240) e Evolution (L327/340): usam `_qty_from_text`,
  então o voto de uma opção "5" chega ao handler já com `qty=0` (e no path
  Evolution até o `option_external_id` se perde).

O título só é conhecido nos handlers de ingest:

- `PollService.upsert_poll` (L371): recebe `event.title`.
- `VoteService.process_vote` (L863): consulta a enquete por `external_poll_id`
  e obtém `titulo`; re-clampa em `qty = _qty(event.qty)` (L934).

A distinção de sessão já existe: `accumulate_session_for_title(titulo)` em
`app/sessions.py` (match por substring "Bernardo").

## Solução (Abordagem A) — restrição migra pro handler de ingest

O parser vira **extração de número cru**. A decisão "restringe ou não" passa
pros dois handlers, onde o título (logo, o tipo de sessão) é conhecido.

### 1. Parser (puro)

- **Novo** `_raw_qty_from_text(value) -> int`: mesma regex de dígitos de
  `_qty_from_text`, porém **sem** o teste de pertinência a `ALLOWED_QTY`
  (retorna o inteiro parseado, ou 0 se ilegível).
- `_normalize_options`: usa `_raw_qty_from_text` e mantém **toda** opção com
  `qty > 0` (descarta só ilegível/zero). Retorna opções cruas.
- Parse de voto (WHAPI ~L240, Evolution ~L327/340): usa `_raw_qty_from_text`,
  pra que **qty crua e label** sobrevivam até o handler.

`_qty` continua existindo — usado no ramo geral de `upsert_poll` (L426) e
`process_vote` (L934). `_qty_from_text` fica **sem uso** após a troca (todos os
4 call-sites migram pro raw) → remover pra não deixar código morto.

### 2. Handlers (onde o título é conhecido)

- **`PollService.upsert_poll`**: calcula
  `restrict = accumulate_session_for_title(title) is None`. Ao gravar
  `enquete_alternativas`: pula `qty <= 0`; se `restrict and qty not in ALLOWED_QTY`,
  pula; grava a qty crua.
- **`VoteService.process_vote`** (L934): substitui `qty = _qty(event.qty)` por:
  - geral (`restrict`): `qty = _qty(event.qty)` (clamp atual, inalterado);
  - Bernardo: `qty = max(int(event.qty or 0), 0)` (qty crua).

  O resto (`votos_eventos`, lookup de `alternativa_id` por qty, `votos` com
  status `in`/`out`, `rebuild_for_poll`/acúmulo) permanece igual.

## Edge cases

- **Gerais inalteradas**: opção "5" continua descartada; subset-sum 24 intacto.
- **Poll sintético de fallback** (`process_vote` L899, opções hardcoded
  3/6/9/12): se um voto "5" do Bernardo criar uma enquete sintética, o
  `alternativa_id` fica `None`, mas `votos.qty=5` é gravado e o acúmulo soma
  normalmente (não depende de `alternativa_id`). Aceitável.
- **`on_conflict="enquete_id,qty"`** nas alternativas: qtys distintas por opção,
  sem conflito novo.
- **Detecção de sessão só por título**: se o título não contiver "Bernardo", a
  enquete é tratada como geral. Consistente com o comportamento atual de
  fechamento (`accumulate_session_for_title`).

## Testes (integração > mock, SQLite real)

- **Geral**: poll com opções 3/4/5/24 → alternativas só 3/4/24 (5 descartada);
  voto "5" não conta; pacote fecha no 24.
- **Bernardo**: poll "... Bernardo ..." com opções 5/10 → alternativas 5 e 10;
  voto "5" grava `votos.qty=5`; acúmulo reflete o total real.
- **Parser**: `_raw_qty_from_text("5") == 5`; `_normalize_options` preserva
  opção "5" com qty>0.
- **Browser**: abrir `/bernardo`, confirmar poll de múltiplos de 5 exibindo as
  opções e acumulando corretamente.

## Arquivos afetados

- `app/services/whatsapp_domain_service.py` — parser + handlers.
- `tests/unit/` — novos casos de parser e ingest (geral vs Bernardo).
