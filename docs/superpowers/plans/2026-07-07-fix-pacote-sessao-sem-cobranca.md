# Fix: pacote de sessão aprovado sem cobrança (PAC015/0707)

## Problema (causa raiz confirmada)

Enquete de **sessão acúmulo** ("Bernardo") — `external_poll_id=OnYKNG2YBTrQVA-gmQBq53D9BN3Gw`,
produto "Calça importada". O **resumo aberto** (`pacotes.sequence_no=0`, `status=open`,
`capacidade_total=total_qty=69`, 16 votos `in`) foi avançado pelo fluxo genérico
`POST /api/dashboard/packages/{id}/advance` em vez do botão "fechar pacote"
(`/api/bernardo/.../close` → `close_accumulated`).

- `advance` `aberto→fechado` (`dashboard.py:868-877`): só marca `status=closed` + friendly_id.
  **Não materializa `pacote_clientes` a partir dos votos.**
- `advance` `fechado→confirmado` (`dashboard.py:879-913`): cria venda+PIX **só pros
  `pacote_clientes` existentes** → lista vazia → **0 vendas, 0 pagamentos**.
- `_derive_state` (`dashboard.py:198-199`): `approved` sem pagamentos → `confirmado` →
  UI mostra **"Aguardando Pagamento"**. Trava: 16 clientes, nenhum PIX.

Só `close_accumulated` (RPC `close_package`) materializa membros; o caminho genérico não.

## Correção (raiz + defesa, com testes)

### Root — `advance` `aberto→fechado`
Se a enquete do pacote é sessão acúmulo (`accumulate_session_for_title`), o "fechar" pelo
fluxo genérico deve delegar a `close_accumulated(enquete_id)` (único caminho que materializa
`pacote_clientes` + dedup + friendly_id + remove o resumo seq 0). Retornar o novo pacote/estado.
- Teste (router): exige `rpc`/`close_package` no `FakeSupabaseClient` → adicionar suporte mínimo.

### Defense — `advance` `fechado→confirmado`
Se `pacote_clientes` vazio **e** `total_qty>0`: recusar com **400** ("pacote sem membros;
refaça o fechamento") em vez de aprovar gerando 0 cobranças. Rede de segurança para qualquer
pacote que chegue a `closed` sem membros por qualquer caminho.
- Teste (router): `FakeSupabaseClient`, pacote closed sem `pacote_clientes` + `total_qty>0` → 400.

### Ajustar teste que documenta o bug
`test_advance_with_to_target_jumps_multiple_steps` codifica "0 vendas mas approved" como
esperado — reescrever pro novo comportamento.

## Remediação do dado em prod (cobrar os 16)

Votos intactos = fonte de verdade. Sequência (staging `alana_staging`? não — é raylook;
validar em dry-run primeiro):
1. Tirar o pacote fantasma de `approved` (tem 0 venda/pagamento/pc → seguro): `DELETE` do
   pacote seq-0 órfão **ou** reset `status=open` + limpar `approved_at/closed_at/confirmed_by/cancel_reason`.
2. `close_accumulated(enquete_id)` → cria pacote real com 16 `pacote_clientes`.
3. Avançar esse pacote `fechado→confirmado` → gera os 16 PIX (Asaas real; fila `ASAAS_MAX_RPS`
   evita 429).
4. Conferir: 16 `pagamentos` `created` com `payment_link`/`pix_payload`.

**Gera cobrança real — exige confirmação explícita e janela controlada.**

## Ordem de execução
1. TDD do fix (local, SQLite) → testes verdes + `pytest tests/unit/`.
2. Commit + push `main` → CI deploy.
3. Remediação prod (passo a passo, confirmado).
