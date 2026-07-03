# Spec — Barra de pesquisa inteligente para adicionar cliente ao pacote

Data: 2026-07-03
Branch: `feat/portal-peca-cancelada-motivo` (feature será commitada aqui salvo instrução contrária)

## Objetivo

Trocar o `<select>` (dropdown) de clientes no bloco "Adicionar cliente" do modal
de detalhe de pacote por um **typeahead server-side** (barra de pesquisa
inteligente). Adicionalmente, corrigir a divergência entre as quantidades de
peças oferecidas na UI e as aceitas pelo backend (fix #3).

Fora de escopo (documentados, não implementados agora): divergência
`"aberto"` vs `"open"` (#1) e guarda nos contadores `total_qty`/`participants_count` (#2).

## Contexto verificado

Fluxo atual de "adicionar cliente ao pacote":

- **Frontend:** `static/dashboard/modal.js`
  - Bloco de adição renderizado só quando `canAdd = canEdit && data.state === "aberto"` (`modal.js:110`, `modal.js:153-168`).
  - `populateClienteSelect(selectEl, pacoteId)` (`modal.js:355-365`) faz
    `GET /api/dashboard/clientes?exclude_pacote=<id>` e popula o `<select>`.
  - Wire-up + submit em `modal.js:334-352`; o confirm lê `select.value` e chama
    `clientAction(pacoteId, "clients", "POST", { cliente_id, qty })` (`modal.js:461-478`).
  - Select de peças oferece **3/6/9/12** (`modal.js:157-162`).
- **Backend (inalterado):** `GET /api/dashboard/clientes?q=&exclude_pacote=`
  (`dashboard.py:1383-1413`) já filtra por `q` (nome ou celular, case-insensitive)
  e exclui quem já está no pacote. Retorna `[{id, nome, celular}, ...]`.
  `POST /api/dashboard/packages/{id}/clients` aceita qty em
  `(3,4,6,8,9,12,16,20,24)` (`dashboard.py:1505`).
- **CSS:** `static/dashboard/modal.css:268-307` (`.rl-client-form`, `.rl-add-client-btn`).
  Tema escuro, accent dourado (`--accent`, `--text-muted`, etc.).

Decisão de rede: **server-side debounced** (backend já suporta `q`; escala pra
base grande). **Nenhuma mudança no backend** para a barra.

## Design

### Componente typeahead (em `modal.js`)

Substitui o `<select data-add-select>` por:

```
<div class="rl-search" data-add-search-wrap>
  <input type="text" data-add-search placeholder="Digite nome ou celular…" autocomplete="off">
  <div class="rl-search-chip" data-add-chip hidden></div>   <!-- chip do selecionado -->
  <ul class="rl-search-results" data-add-results hidden></ul>
</div>
```

Estado local (no closure do `wire`):

- `selectedClienteId` — `null` até o usuário escolher um resultado.
- `lastQuery` — último termo buscado, pra descartar respostas obsoletas (corrida).
- `debounceTimer` — handle do `setTimeout`.
- `activeIndex` — item destacado pra navegação por teclado (`-1` = nenhum).

### Comportamento

1. **Foco / vazio:** placeholder "Digite nome ou celular…"; lista oculta;
   nenhuma linha. Sem chamada de rede.
2. **≥ 2 caracteres:** debounce 250ms →
   `GET /api/dashboard/clientes?q=<termo>&exclude_pacote=<pacoteId>`.
   - Ao voltar, se `termo !== lastQuery`, **descartar** (resposta obsoleta).
   - Renderiza cada resultado como `nome (celular)` — mesmo formato de hoje,
     escapando com o `escape()` já existente no arquivo.
3. **Escolher resultado (clique ou Enter no destacado):**
   - Fixa `selectedClienteId = c.id`.
   - Mostra o **chip** (`data-add-chip`) com `nome (celular)` + botão `×`.
   - Esvazia e oculta o input de busca + a lista de resultados.
4. **Remover chip (×):** `selectedClienteId = null`, some o chip, reaparece o
   input de busca vazio e focado.
5. **Editar texto (input event):** sempre reseta `selectedClienteId = null`
   (impede submeter id de uma busca anterior). Como após escolher o input fica
   escondido atrás do chip, na prática o reset ocorre em nova digitação.
6. **Estados de lista:** "Buscando…" enquanto o fetch está em voo;
   "Nenhum cliente encontrado" quando o retorno é vazio.
7. **Teclado:** ↑/↓ move `activeIndex` (com scroll into view), Enter seleciona o
   item ativo, Esc fecha a lista (`data-add-results` hidden) sem limpar o texto.
8. **Submit (`data-add-confirm`):** lê `selectedClienteId`; se `null`,
   `toast("Selecione um cliente", "error")` (igual à validação atual). Senão,
   `clientAction(pacoteId, "clients", "POST", { cliente_id: selectedClienteId, qty })`.
9. **Cancelar (`data-add-cancel`):** reseta estado (chip, input, `selectedClienteId`),
   esconde o form e reexibe o botão "+ Adicionar cliente" — comportamento atual.

### Fix #3 — qty

Trocar as `<option>` de `data-add-qty` de `3/6/9/12` para o set completo do
backend: **3, 4, 6, 8, 9, 12, 16, 20, 24**, mantendo `6` como `selected`.

### Remoção

`populateClienteSelect` (`modal.js:355-365`) sai; a lógica passa a viver no
wire-up do typeahead.

### CSS (novo, em `modal.css`)

Reaproveitar tokens do tema (dark + accent dourado). Classes novas:

- `.rl-search` — wrapper `position: relative` (pra dropdown absoluto).
- `.rl-search-results` — `position: absolute`, lista rolável (`max-height`),
  fundo `#111113`, borda sutil, `z-index` acima do modal-body.
- `.rl-search-results li` — item; `.is-active` destaca o navegado por teclado
  (hover e teclado usam o mesmo realce).
- `.rl-search-chip` — pill com nome+celular e `×`, no estilo dos pills existentes.

## Testes / validação

- **Sem suíte de front** (JS vanilla). Validação é **manual no browser** via
  Playwright MCP contra o dev local (SQLite, `RAYLOOK_SANDBOX=true`).
- Roteiro:
  1. Subir dev local (`uvicorn main:app` na 8000) com `DASHBOARD_AUTH_DISABLED=true`.
  2. Abrir modal de um pacote **aberto** → "+ Adicionar cliente".
  3. Digitar 1 char: nada busca. Digitar 2+: aparece "Buscando…" e depois resultados.
  4. Navegar por teclado (↑/↓/Enter), escolher → chip aparece, lista some.
  5. Remover chip → input volta. Escolher de novo por clique.
  6. Confirmar com qty ≠ default (ex.: 8, que antes nem existia na UI) → cliente
     entra no pacote; modal recarrega e lista atualiza.
  7. Confirmar sem selecionar → toast de erro.
- Sanidade backend: `DASHBOARD_AUTH_DISABLED=true pytest tests/unit/ -v` (garantir
  que nada quebrou; a rota não muda).

## Git / deploy

- Commits pequenos: (a) fix #3 qty, (b) barra de pesquisa (JS), (c) CSS.
- **Não fazer push sem aprovação do usuário** (instrução explícita).
