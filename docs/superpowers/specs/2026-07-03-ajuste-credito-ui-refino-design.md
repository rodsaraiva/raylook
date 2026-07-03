# Spec — Refino visual do painel de ajuste de crédito

Data: 2026-07-03
Branch: `feat/portal-peca-cancelada-motivo` (continuação; não fazer push sem aprovação)

## Objetivo

Realinhar o painel "Ajustar crédito" (aba Créditos) ao padrão visual do dashboard.
Hoje ele reusa `.rl-client-form` (herdado do modal de pacote): **borda tracejada
dourada, padding grande e campos empilhados/quebrando em linhas** — destoa do
Financeiro e sobra espaço em branco. Vira uma **barra compacta em linha**, sem
caixa tracejada, no idioma do app.

**Só reestilização.** Zero mudança de comportamento: todos os hooks `data-cr-*`, os
`input[name="cr-direction"]`, os handlers do `finance.js`, o endpoint e o service
ficam intactos.

## Contexto verificado

- Markup atual: `templates/dashboard_v2.html:1250` — `<div id="credits-adjust-form"
  class="rl-client-form" hidden style="margin:0 0 12px;">` com `<label>` em maiúsculas
  (Cliente/Ação/Valor/Motivo), radios `cr-direction` (add checked / remove),
  `[data-cr-search]`+`[data-cr-chip]`+`[data-cr-results]`, `[data-cr-valor]`,
  `[data-cr-motivo]`, `[data-cr-confirm]`/`[data-cr-cancel]`.
- `.rl-client-form` (dashed border) e `.rl-search*` vivem em `static/dashboard/modal.css`.
  O problema é só o **container externo** (`.rl-client-form`); o typeahead interno
  (`.rl-search`, dropdown de resultados, chip) já é consistente e **permanece**.
- Padrão visual do dashboard (do `<style>` inline de `dashboard_v2.html`): cards com
  `border: 1px solid var(--card-border)`, cantos `var(--radius-md)`; pills
  `border-radius: 999px`; inputs `border: 1px solid rgba(255,255,255,0.12); border-radius: 8px`.
- `finance.js` lê `form.querySelector('input[name="cr-direction"]:checked').value` — o
  toggle DEVE manter esses radios funcionando.

## Design

### 1. Markup (`templates/dashboard_v2.html`, bloco `#credits-adjust-form`)

- Trocar `class="rl-client-form"` por `class="credits-adjust-bar"`.
- **Remover os `<label>` em maiúsculas** de Cliente/Valor/Motivo (fonte do espaço em
  branco). Usar placeholders: busca já tem (`Digite nome ou celular…`); `[data-cr-valor]`
  → `placeholder="Valor (R$)"`; `[data-cr-motivo]` → `placeholder="Motivo"`.
- **Toggle Adicionar/Remover = pills segmentadas** preservando os radios: envolver cada
  radio num `<label class="seg-pill">` com o radio *dentro* (visualmente escondido) e o
  texto ao lado. Estrutura:

```html
<div class="seg" role="group" aria-label="Ação">
    <label class="seg-pill"><input type="radio" name="cr-direction" value="add" checked> Adicionar</label>
    <label class="seg-pill"><input type="radio" name="cr-direction" value="remove"> Remover</label>
</div>
```

Assim `input[name="cr-direction"]:checked` continua válido pro `finance.js`.
- Manter `[data-cr-search-wrap]`/`[data-cr-search]`/`[data-cr-chip]`/`[data-cr-results]`,
  `[data-cr-valor]`, `[data-cr-motivo]`, `[data-cr-confirm]`, `[data-cr-cancel]` — nomes
  idênticos.
- Ordem na barra: busca de cliente → toggle (add/remove) → valor → motivo → Salvar → Cancelar.

### 2. CSS (novo, no `<style>` inline de `dashboard_v2.html`, junto dos estilos do Financeiro)

```css
.credits-adjust-bar {
    display: flex; align-items: center; flex-wrap: wrap; gap: 8px;
    margin: 0 0 12px; padding: 10px 12px;
    background: rgba(255,255,255,0.03);
    border: 1px solid var(--card-border);
    border-radius: var(--radius-md);
}
.credits-adjust-bar .rl-search { flex: 0 1 240px; min-width: 180px; }
.credits-adjust-bar input[type="number"],
.credits-adjust-bar input[data-cr-motivo] {
    padding: 7px 10px; font-size: 13px; font-family: inherit;
    border: 1px solid rgba(255,255,255,0.12); border-radius: 8px;
    background: rgba(255,255,255,0.05); color: var(--text-primary);
}
.credits-adjust-bar input[data-cr-valor] { width: 110px; }
.credits-adjust-bar input[data-cr-motivo] { flex: 1 1 160px; min-width: 140px; }

/* toggle segmentado (pills) */
.credits-adjust-bar .seg { display: inline-flex; gap: 4px;
    background: rgba(255,255,255,0.05); border-radius: 999px; padding: 3px; }
.credits-adjust-bar .seg-pill {
    display: inline-flex; align-items: center; gap: 4px;
    padding: 5px 12px; border-radius: 999px; cursor: pointer;
    font-size: 12px; font-weight: 600; color: var(--text-muted);
    transition: var(--transition);
}
.credits-adjust-bar .seg-pill input { position: absolute; opacity: 0; width: 0; height: 0; }
.credits-adjust-bar .seg-pill:has(input:checked) { background: var(--accent); color: var(--bg-main); }

/* botões: reusar .confirm/.cancel? não — usar os do dashboard */
.credits-adjust-bar .cr-save { background: var(--accent); color: var(--bg-main);
    border: none; border-radius: 8px; padding: 7px 14px; font-size: 12px; font-weight: 700; cursor: pointer; }
.credits-adjust-bar .cr-cancel { background: transparent; color: var(--text-muted);
    border: 1px solid rgba(255,255,255,0.12); border-radius: 8px; padding: 7px 12px; font-size: 12px; cursor: pointer; }
```

(Os botões `[data-cr-confirm]`/`[data-cr-cancel]` ganham as classes `cr-save`/`cr-cancel`
no lugar de `confirm`/`cancel`. Alternativa: manter `.confirm`/`.cancel` do modal.css —
decisão de implementação; o importante é o visual no padrão.)

### 3. Sem tocar

`finance.js` (handlers/hooks), `credit_service`, endpoint, `modal.css` (as classes
`.rl-search*` continuam servindo o typeahead). Sem cache-bust de JS (só o template
mudou; Jinja serve fresco).

## Testes / validação

Sem suíte de front — validação **manual no browser** (Playwright MCP), DB scratch:
1. Abrir aba Créditos → botão "Ajustar crédito" → a barra abre **em linha, sem caixa
   tracejada, compacta**, alinhada ao Financeiro.
2. Toggle pills alterna add/remove (radio por baixo muda).
3. Fluxo funcional intacto: buscar cliente → chip → valor+motivo → Salvar adiciona;
   Remover reduz; guards de campo vazio; over-remove bloqueado.
4. Screenshot antes/depois; console limpo.

## Fora de escopo

- Mudança de comportamento, endpoint ou service.
- Redesign de outras partes da aba Créditos (tabela/extrato).

## Git

Commits pequenos: (a) markup do painel; (b) CSS da barra. Não fazer push sem aprovação.
