# Spec — Extrato inline (accordion) + botão "Ver extrato" no padrão

Data: 2026-07-03
Branch: `feat/portal-peca-cancelada-motivo` (continuação; não fazer push sem aprovação)

## Objetivo

Na aba Créditos, corrigir dois problemas do "Ver extrato":

1. **Bug de posição:** o extrato hoje renderiza sempre num `<div id="credits-ledger">`
   fixo **depois da tabela inteira** — aparece no fim da página, nunca sob a linha do
   cliente clicado. Passar a exibir o extrato **numa linha expandida logo abaixo da
   linha do cliente** (accordion, 1 aberto por vez).
2. **Botão fora do padrão:** `.btn-credits-ledger` não tem CSS → cai no `<button>` cru
   (quadrado/cinza). Estilizar como botão secundário do dashboard (ghost/pill sutil).

Escopo só de frontend. Backend (`GET /api/finance/credits?cliente_id=`) inalterado.

## Contexto verificado

- Markup: `templates/dashboard_v2.html` — tabela `#credits-table` (`tbody#credits-table-body`)
  e, **após a tabela**, `<div id="credits-ledger"></div>` (linha 1312). Colunas: Cliente,
  Celular, Saldo, (ação) — 4 colunas.
- `static/js/finance.js`:
  - `renderCredits()` (~541-554): monta cada `<tr class="client-row">` com o botão
    `<button class="btn-credits-ledger" data-cliente-id="…">Ver extrato</button>`.
  - `loadCreditsLedger(clienteId)` (~556-562): `GET …?cliente_id=`, seta
    `state.creditsLedgerCliente`, chama `renderCreditsLedger`.
  - `renderCreditsLedger(ledger)` (~564-587): renderiza `<table class="charges-mini">`
    (colunas Data/Tipo/Valor/Descrição) **dentro de `#credits-ledger`**.
  - Delegação de clique em `#finance-view-credits` (~590-594): `.btn-credits-ledger[data-cliente-id]`
    → `loadCreditsLedger`.
  - `loadCredits()` (~516-524): recarrega a lista; hoje faz `el("credits-ledger").innerHTML=""`
    e zera `state.creditsLedgerCliente`.
  - Integração com o ajuste (`wireCreditAdjust`): após add/remove, se
    `state.creditsLedgerCliente === clienteId`, chama `loadCreditsLedger(clienteId)` pra
    atualizar o extrato aberto.
- `.btn-credits-ledger` não tem regra CSS (grep vazio em base.css/template). `.charges-mini`
  já tem estilo (usado em outras minitabelas).
- Cache-bust atual do finance.js: `templates/dashboard_v2.html` → `finance.js?v=20260703`.

## Design

### 1. Extrato como linha expandida (accordion) — `static/js/finance.js`

- **Toggle:** ao clicar `.btn-credits-ledger` de um cliente:
  - Se já existe uma linha de extrato aberta **desse** cliente → **fechar** (remover a
    `<tr>` de extrato, botão volta a "Ver extrato", `state.creditsLedgerCliente = null`).
  - Senão → **fechar qualquer extrato aberto** (accordion), buscar o ledger e **inserir**
    uma nova linha logo após a `<tr>` do cliente.
- **Linha de extrato:** `<tr class="credits-ledger-row" data-ledger-for="<clienteId>">
  <td colspan="4">…</td></tr>`, contendo a mini-tabela `.charges-mini` (mesmas colunas
  Data/Tipo/Valor/Descrição já usadas em `renderCreditsLedger`). Estado vazio: "Sem
  movimentações de crédito para este cliente."
- **Botão:** a linha aberta tem o botão como "Ocultar"; as demais, "Ver extrato".
  (Marcar `aria-expanded` no botão.)
- **Identificar a `<tr>` do cliente:** o botão vive na `<tr class="client-row">`; usar
  `btn.closest("tr")` como âncora pra inserir a linha de extrato via `after()`.
- **`state.creditsLedgerCliente`** continua marcando o cliente aberto (mantém a integração
  do ajuste). `loadCreditsLedger(clienteId)` passa a **inserir/atualizar a linha inline**
  (não mais o `#credits-ledger`). Reescrever `renderCreditsLedger` para receber o
  `clienteId` e renderizar na linha correta (criar se não existir).
- **`loadCredits()`** (reload da lista): como o `renderCredits` recria o `tbody`, qualquer
  linha de extrato some naturalmente; setar `state.creditsLedgerCliente = null`. Remover a
  referência a `el("credits-ledger")`.
- **Após ajuste** (add/remove): se havia extrato aberto pro cliente ajustado, `loadCredits()`
  recria a lista (fecha o extrato). Para manter a UX, após `loadCredits()` reabrir o extrato
  do cliente ajustado se estava aberto — reusar o `clienteId` já capturado no handler do
  ajuste chamando `loadCreditsLedger(clienteId)` (que agora insere a linha inline).

### 2. Remover o `<div id="credits-ledger">` órfão — `templates/dashboard_v2.html`

Deletar a linha `<div id="credits-ledger"></div>` (1312) — não é mais usada.

### 3. CSS (no `<style>` do `dashboard_v2.html`, junto dos estilos do Financeiro)

```css
/* botão "Ver extrato"/"Ocultar" — ghost sutil */
.btn-credits-ledger {
    background: transparent; color: var(--text-secondary);
    border: 1px solid rgba(255,255,255,0.14); border-radius: 8px;
    padding: 5px 12px; font-size: 12px; font-weight: 600; font-family: inherit;
    cursor: pointer; transition: var(--transition);
}
.btn-credits-ledger:hover { background: rgba(255,255,255,0.06); color: var(--text-primary); }
.btn-credits-ledger[aria-expanded="true"] { border-color: var(--accent); color: var(--accent); }

/* linha expandida do extrato */
.credits-ledger-row > td { padding: 0 13px 12px; background: rgba(255,255,255,0.02); }
.credits-ledger-row .charges-mini { margin-top: 4px; }
```

(`--text-secondary`, `--text-primary`, `--accent`, `--transition` confirmados em
`static/dashboard/base.css`; `.charges-mini` já estilizada em `dashboard_v2.html:846`.)

### Sem tocar

Backend, endpoint, `modal.css`, `credit_service`. O typeahead do painel de ajuste
(`.rl-search*`, `.credits-adjust-bar`) não muda.

## Testes / validação

Sem suíte de front — validação **manual no browser** (Playwright MCP), DB scratch com ≥2
clientes com saldo:
1. Clicar "Ver extrato" na 1ª linha → extrato abre **logo abaixo dela** (não no fim);
   botão vira "Ocultar".
2. Clicar "Ver extrato" na 2ª linha → o 1º fecha, o 2º abre sob a 2ª linha (accordion).
3. Clicar "Ocultar" → fecha; botão volta a "Ver extrato".
4. Botão com estilo do padrão (ghost/pill), não quadrado cru.
5. Ajustar crédito de um cliente com extrato aberto → extrato reflete a nova linha.
6. Console limpo; screenshot.

## Fora de escopo

- Mudança no backend do extrato.
- Paginação/filtro do extrato.

## Git

Commits: (a) CSS + remoção do div; (b) lógica inline no finance.js + cache-bust. Não fazer
push sem aprovação.
