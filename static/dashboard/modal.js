// Modal compartilhado entre os 5 mockups. Abre drill-down de um pacote.
//   RaylookModal.open(pacoteId)    → abre modal e carrega dados
//   RaylookModal.close()           → fecha
//   RaylookModal.toast(msg, kind)  → notificação rápida

const RaylookModal = (() => {
    let overlay = null;
    let toastEl = null;

    function ensureDom() {
        if (!overlay) {
            overlay = document.createElement("div");
            overlay.className = "rl-modal-overlay";
            overlay.innerHTML = `<div class="rl-modal" role="dialog" aria-modal="true"></div>`;
            document.body.appendChild(overlay);
            overlay.addEventListener("click", (e) => {
                if (e.target === overlay) close();
            });
            document.addEventListener("keydown", (e) => {
                if (e.key === "Escape") close();
            });
        }
        if (!toastEl) {
            toastEl = document.createElement("div");
            toastEl.className = "rl-toast";
            document.body.appendChild(toastEl);
        }
    }

    async function open(pacoteId) {
        ensureDom();
        overlay.classList.add("open");
        const body = overlay.querySelector(".rl-modal");
        body.innerHTML = `<div class="rl-modal-loading">Carregando detalhes…</div>`;
        try {
            const resp = await fetch(`/api/dashboard/packages/${pacoteId}`, { credentials: "include" });
            if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
            const data = await resp.json();
            body.innerHTML = render(data);
            wire(body, pacoteId, data);
        } catch (err) {
            body.innerHTML = `<button class="rl-modal-close" data-close>&times;</button>
                              <div class="rl-modal-error">Falha ao carregar: ${escape(err.message)}</div>`;
            body.querySelector("[data-close]")?.addEventListener("click", close);
        }
    }

    function close() {
        if (overlay) overlay.classList.remove("open");
    }

    function toast(msg, kind = "") {
        ensureDom();
        toastEl.textContent = msg;
        toastEl.className = `rl-toast show ${kind}`;
        clearTimeout(toast._t);
        toast._t = setTimeout(() => {
            toastEl.classList.remove("show");
        }, 2200);
    }

    let confirmDialog = null;
    function confirmModal(message, opts = {}) {
        const { okLabel = "Confirmar", cancelLabel = "Cancelar", danger = false } = opts;
        if (!confirmDialog) {
            confirmDialog = document.createElement("div");
            confirmDialog.className = "rl-confirm-overlay";
            confirmDialog.innerHTML = `
                <div class="rl-confirm" role="alertdialog" aria-modal="true">
                    <div class="rl-confirm-msg"></div>
                    <div class="rl-confirm-actions">
                        <button class="rl-confirm-cancel" data-no></button>
                        <button class="rl-confirm-ok" data-yes></button>
                    </div>
                </div>`;
            document.body.appendChild(confirmDialog);
        }
        confirmDialog.querySelector(".rl-confirm-msg").textContent = message;
        const okBtn = confirmDialog.querySelector("[data-yes]");
        const cancelBtn = confirmDialog.querySelector("[data-no]");
        okBtn.textContent = okLabel;
        cancelBtn.textContent = cancelLabel;
        okBtn.classList.toggle("danger", !!danger);

        return new Promise(resolve => {
            const cleanup = (val) => {
                confirmDialog.classList.remove("open");
                okBtn.onclick = null;
                cancelBtn.onclick = null;
                confirmDialog.onclick = null;
                document.removeEventListener("keydown", onKey);
                resolve(val);
            };
            const onKey = (e) => {
                if (e.key === "Escape") cleanup(false);
                else if (e.key === "Enter") cleanup(true);
            };
            okBtn.onclick = () => cleanup(true);
            cancelBtn.onclick = () => cleanup(false);
            confirmDialog.onclick = (e) => { if (e.target === confirmDialog) cleanup(false); };
            document.addEventListener("keydown", onKey);
            confirmDialog.classList.add("open");
            cancelBtn.focus();
        });
    }

    function render(data) {
        const L = window.RaylookDashboard;
        const canEdit = data.state !== "enviado" && data.state !== "cancelled";
        const canAdd = canEdit && data.state === "aberto";
        const canSwap = canEdit && data.state !== "aberto";

        const isConfirmado = data.state === "confirmado";
        const rows = data.clientes.map(cli => {
            let pill;
            if (cli.is_voter_only) {
                pill = `<span class="rl-pay-pill" style="background:rgba(250,204,21,0.16);color:var(--step-aberto);">candidato</span>`;
            } else if (cli.pagamento_status) {
                pill = `<span class="rl-pay-pill ${cli.pagamento_status}">${L.payLabel(cli.pagamento_status)}</span>`;
            } else {
                pill = "—";
            }
            const muted = cli.is_voter_only ? 'style="color:var(--text-muted);"' : '';
            const subtotalFmt = `<span ${muted}>${cli.is_voter_only ? "est. " : ""}${L.moneyFull(cli.subtotal || 0)}</span>`;
            const commFmt = `<span ${muted}>${L.moneyFull(cli.commission_amount || 0)}</span>`;
            const canMarkPaid = isConfirmado && cli.pagamento_status && cli.pagamento_status !== "paid";
            const markPaidBtn = canMarkPaid
                ? `<button class="rl-btn-mark-paid" data-mark-paid="${cli.cliente_id}" data-cliente-nome="${escape(cli.nome || '')}" data-cliente-celular="${escape(cli.celular || '')}">Marcar pago</button>`
                : "";
            const actions = canEdit ? `
                <div class="rl-row-actions">
                    ${markPaidBtn}
                    ${canSwap ? `<button class="rl-btn-swap" data-swap="${cli.cliente_id}" data-cliente-nome="${escape(cli.nome || '')}" data-cliente-celular="${escape(cli.celular || '')}">Substituir</button>` : ""}
                    <button class="danger" title="Remover do pacote" data-remove="${cli.cliente_id}" data-cliente-nome="${escape(cli.nome || '')}" data-cliente-celular="${escape(cli.celular || '')}">Remover</button>
                </div>` : "";
            return `<tr>
                <td>
                    <div class="name">${escape(cli.nome || "?")}</div>
                    <div class="phone">${escape(cli.celular || "")}</div>
                </td>
                <td class="num">${cli.qty}</td>
                <td class="num">${subtotalFmt}</td>
                <td class="num">${commFmt}</td>
                <td>${pill}</td>
                <td class="num">${actions}</td>
            </tr>`;
        }).join("") || `<tr><td colspan="6" style="text-align:center;color:var(--text-muted);font-style:italic;">Sem clientes associados ainda.</td></tr>`;

        const clientesSectionTitle = data.clientes.length && data.clientes[0].is_voter_only
            ? "Candidatos na enquete (ainda não consolidados)"
            : "Clientes no pacote";

        const addBlock = canAdd
            ? `<button class="rl-add-client-btn" data-add-client>+ Adicionar cliente</button>
               <div class="rl-client-form" data-add-form hidden>
                   <label>Cliente</label>
                   <div class="rl-search" data-add-search-wrap>
                       <input type="text" data-add-search placeholder="Digite nome ou celular…" autocomplete="off">
                       <div class="rl-search-chip" data-add-chip hidden></div>
                       <ul class="rl-search-results" data-add-results hidden></ul>
                   </div>
                   <label>Peças</label>
                   <select data-add-qty>
                       <option value="3">3</option>
                       <option value="4">4</option>
                       <option value="6" selected>6</option>
                       <option value="8">8</option>
                       <option value="9">9</option>
                       <option value="12">12</option>
                       <option value="16">16</option>
                       <option value="20">20</option>
                       <option value="24">24</option>
                   </select>
                   <button class="confirm" data-add-confirm>Adicionar</button>
                   <button class="cancel" data-add-cancel>Cancelar</button>
               </div>`
            : "";

        const tl = data.timeline.map(t => {
            const when = new Date(t.at).toLocaleString("pt-BR", {
                day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit",
            });
            return `<li>
                <strong>${L.STATE_LABELS[t.state] || t.state}</strong>
                <span class="rl-tl-time">${when}</span>
                <span class="rl-tl-note">${escape(t.note || "")}</span>
            </li>`;
        }).join("") || `<li style="list-style:none;padding:0;color:var(--text-muted);font-style:italic;">Sem transições registradas.</li>`;

        const prod = data.produto || {};
        const pacoteRef = data.friendly_id || (data.sequence_no != null ? `seq #${data.sequence_no}` : "—");
        const title = prod.nome
            ? `${escape(prod.nome)} — ${escape(pacoteRef)}`
            : `Pacote ${escape(pacoteRef)}`;
        const totalValue = data.clientes.reduce((a, c) => a + (c.total_amount || 0), 0);

        const isFinal = data.state === "enviado" || data.state === "cancelled";

        const REASON_LABELS = {
            faltando_pecas: "Faltando peças",
            tamanhos_trocados: "Tamanhos trocados",
            cores_trocadas: "Cores trocadas",
            modelo_errado: "Modelo errado",
            pacote_com_defeito: "Pacote com defeito",
            cancelado_fornecedor: "Cancelado pelo fornecedor",
            outros: "Outros",
        };
        const pendingReasons = Array.isArray(data.pending_reasons) ? data.pending_reasons : [];
        const pendingHtml = (data.state === "pendente" && pendingReasons.length) ? `
            <div class="rl-section" style="background:rgba(248,113,113,0.06);border:1px solid rgba(248,113,113,0.22);border-radius:8px;padding:10px 12px;">
                <div style="font-size:0.75rem;color:#f87171;text-transform:uppercase;letter-spacing:0.05em;font-weight:600;margin-bottom:6px;">Motivos da pendência</div>
                <div>${pendingReasons.map(r => `<span style="display:inline-block;padding:2px 8px;margin:2px 4px 2px 0;border-radius:999px;background:rgba(248,113,113,0.16);color:#f87171;font-size:0.85rem;">${escape(REASON_LABELS[r] || r)}</span>`).join("")}</div>
                ${data.pending_observations ? `<div style="margin-top:6px;font-size:0.85rem;color:var(--text-muted);font-style:italic;">"${escape(data.pending_observations)}"</div>` : ""}
            </div>` : "";

        return `
            <button class="rl-modal-close" data-close>&times;</button>
            <h2>${title}</h2>
            <div class="rl-sub">
                ${L.pill(data.state)}
                <span>${data.total_qty ?? data.capacidade_total} / ${data.capacidade_total} peças</span>
                ${data.enquete?.external_poll_id ? `<span>· ${escape(data.enquete.external_poll_id)}</span>` : ""}
            </div>
            ${pendingHtml}

            <div class="rl-section">
                <div class="rl-metrics">
                    <div class="rl-metric"><div class="l">Clientes</div><div class="v">${data.clientes.length}</div></div>
                    <div class="rl-metric"><div class="l">Peças</div><div class="v">${Math.min(data.total_qty || 0, data.capacidade_total) || data.capacidade_total}</div></div>
                    <div class="rl-metric"><div class="l">Valor total</div><div class="v money">${L.moneyFull(totalValue)}</div></div>
                    <div class="rl-metric"><div class="l">PDF etiqueta</div><div class="v" style="font-size:12px;">${data.pdf_file_name ? "✓ gerado" : "—"}</div></div>
                </div>
            </div>

            <div class="rl-section">
                <h3>${clientesSectionTitle}</h3>
                <table class="rl-table">
                    <thead><tr><th>Nome</th><th class="num">Peças</th><th class="num">Valor</th><th class="num">Comissão</th><th>Pagamento</th><th></th></tr></thead>
                    <tbody>${rows}</tbody>
                </table>
                ${addBlock}
            </div>

            <div class="rl-section">
                <h3>Histórico</h3>
                <ul class="rl-timeline">${tl}</ul>
            </div>

            <div class="rl-actions">
                <button class="rl-btn-primary" data-action="advance" ${isFinal ? "disabled" : ""}>
                    ⏭️ Avançar etapa
                </button>
                ${data.pdf_file_name ? `<a class="rl-btn-ghost" href="/api/dashboard/packages/${data.id}/etiqueta.pdf" target="_blank" rel="noopener" style="text-decoration:none;">📄 Baixar etiqueta</a>` : ""}
                ${!isFinal ? `<button class="rl-btn-danger" data-action="cancel">Cancelar pacote</button>` : ""}
                <button class="rl-btn-ghost" data-close>Fechar</button>
            </div>
        `;
    }

    function wire(body, pacoteId, data) {
        body.querySelectorAll("[data-close]").forEach(el => el.addEventListener("click", close));

        body.querySelectorAll("[data-action]").forEach(btn => {
            btn.addEventListener("click", async () => {
                const action = btn.dataset.action;
                let cancelReason = null;
                if (action === "cancel") {
                    const r = window.RaylookCancelReason ? await window.RaylookCancelReason() : null;
                    if (!r) return;
                    cancelReason = r.cancel_reason;
                }
                btn.disabled = true;
                const old = btn.textContent;
                btn.textContent = "…";
                try {
                    const url = `/api/dashboard/packages/${pacoteId}/${action}`;
                    const initBody = cancelReason ? { cancel_reason: cancelReason } : undefined;
                    let resp = await fetch(url, {
                        method: "POST",
                        credentials: "include",
                        ...(initBody ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(initBody) } : {}),
                    });
                    if (resp.status === 409 && action === "cancel") {
                        const info = await resp.json().catch(() => ({}));
                        const lista = (info.paid_clients || [])
                            .map(c => `  • ${c.cliente_nome || "cliente"} — R$ ${Number(c.total_amount || 0).toFixed(2)}`)
                            .join("\n");
                        const aviso =
                            `⚠️ ${info.paid_count} cliente(s) já pagaram este pacote:\n\n${lista}\n\n` +
                            `O valor pago de cada um vira CRÉDITO na plataforma. Não há estorno em dinheiro.\n\nContinuar?`;
                        if (!await confirmModal(aviso, { okLabel: "Cancelar mesmo assim", danger: true })) {
                            btn.disabled = false; btn.textContent = old; return;
                        }
                        resp = await fetch(url, {
                            method: "POST",
                            credentials: "include",
                            headers: { "Content-Type": "application/json" },
                            body: JSON.stringify({ cancel_reason: cancelReason, force: true }),
                        });
                    }
                    if (!resp.ok) {
                        const err = await resp.json().catch(() => ({ detail: `HTTP ${resp.status}` }));
                        throw new Error(err.detail || "Falha");
                    }
                    const payload = await resp.json();
                    toast(messageFor(action, payload), "success");
                    close();
                    if (window.RaylookReload) await window.RaylookReload();
                } catch (err) {
                    toast(`Erro: ${err.message}`, "error");
                    btn.disabled = false;
                    btn.textContent = old;
                }
            });
        });

        // Marcar pagamento individual como pago
        body.querySelectorAll("[data-mark-paid]").forEach(btn => {
            btn.addEventListener("click", async () => {
                const label = clienteLabel(btn.dataset.clienteNome, btn.dataset.clienteCelular);
                if (!await confirmModal(`Marcar pagamento de ${label} como pago?`, { okLabel: "Marcar pago" })) return;
                btn.disabled = true;
                await clientAction(pacoteId, `clients/${btn.dataset.markPaid}/mark-paid`, "POST");
            });
        });

        // Remover cliente
        body.querySelectorAll("[data-remove]").forEach(btn => {
            btn.addEventListener("click", async () => {
                const label = clienteLabel(btn.dataset.clienteNome, btn.dataset.clienteCelular);
                if (!await confirmModal(`Remover ${label} do pacote?`, { okLabel: "Remover", danger: true })) return;
                btn.disabled = true;
                await clientAction(pacoteId, `clients/${btn.dataset.remove}`, "DELETE");
            });
        });

        // Substituir cliente por outro voto da mesma enquete
        body.querySelectorAll("[data-swap]").forEach(btn => {
            btn.addEventListener("click", () =>
                openSwapForm(body, pacoteId, btn.dataset.swap, btn.dataset.clienteNome, btn.dataset.clienteCelular));
        });

        // Adicionar cliente
        const addBtn = body.querySelector("[data-add-client]");
        const addForm = body.querySelector("[data-add-form]");
        if (addBtn && addForm) {
            const searchInput = addForm.querySelector("[data-add-search]");
            const resultsEl   = addForm.querySelector("[data-add-results]");
            const chipEl      = addForm.querySelector("[data-add-chip]");

            let selectedClienteId = null;
            let lastQuery = "";
            let debounceTimer = null;
            let activeIndex = -1;
            let currentResults = [];

            function resetSearch() {
                selectedClienteId = null; lastQuery = ""; activeIndex = -1; currentResults = [];
                clearTimeout(debounceTimer);
                searchInput.value = "";
                searchInput.hidden = false;
                chipEl.hidden = true; chipEl.innerHTML = "";
                resultsEl.hidden = true; resultsEl.innerHTML = "";
            }

            function selectCliente(c) {
                selectedClienteId = c.id;
                chipEl.innerHTML = `<span>${escape(c.nome || "?")} <span class="rl-search-phone">${escape(c.celular || "")}</span></span>`
                    + `<button type="button" data-chip-clear aria-label="Remover">&times;</button>`;
                chipEl.hidden = false;
                searchInput.hidden = true;
                resultsEl.hidden = true; resultsEl.innerHTML = "";
                currentResults = []; activeIndex = -1;
                chipEl.querySelector("[data-chip-clear]").addEventListener("click", () => {
                    selectedClienteId = null;
                    chipEl.hidden = true; chipEl.innerHTML = "";
                    searchInput.hidden = false; searchInput.value = ""; searchInput.focus();
                });
            }

            function renderResults() {
                if (!currentResults.length) {
                    resultsEl.innerHTML = `<li class="rl-search-empty">Nenhum cliente encontrado</li>`;
                    resultsEl.hidden = false; return;
                }
                resultsEl.innerHTML = currentResults.map((c, i) =>
                    `<li data-idx="${i}" class="${i === activeIndex ? "is-active" : ""}">`
                    + `${escape(c.nome || "?")} <span class="rl-search-phone">${escape(c.celular || "")}</span></li>`
                ).join("");
                resultsEl.hidden = false;
                resultsEl.querySelectorAll("li[data-idx]").forEach(li => {
                    li.addEventListener("mousedown", (e) => {          // mousedown: antes do blur
                        e.preventDefault();
                        selectCliente(currentResults[parseInt(li.dataset.idx, 10)]);
                    });
                });
            }

            async function runSearch(term) {
                resultsEl.innerHTML = `<li class="rl-search-empty">Buscando…</li>`;
                resultsEl.hidden = false;
                try {
                    const resp = await fetch(
                        `/api/dashboard/clientes?q=${encodeURIComponent(term)}&exclude_pacote=${pacoteId}`,
                        { credentials: "include" });
                    if (term !== lastQuery) return;                    // resposta obsoleta
                    currentResults = resp.ok ? await resp.json() : [];
                    activeIndex = -1;
                    renderResults();
                } catch (_e) {
                    if (term !== lastQuery) return;
                    currentResults = []; renderResults();
                }
            }

            searchInput.addEventListener("input", () => {
                selectedClienteId = null;                              // editar reseta seleção
                const term = searchInput.value.trim();
                lastQuery = term;
                clearTimeout(debounceTimer);
                if (term.length < 2) { resultsEl.hidden = true; resultsEl.innerHTML = ""; currentResults = []; return; }
                debounceTimer = setTimeout(() => runSearch(term), 250);
            });

            searchInput.addEventListener("keydown", (e) => {
                if (e.key === "Escape") {
                    if (!resultsEl.hidden) { e.stopPropagation(); resultsEl.hidden = true; }
                    return;
                }
                if (resultsEl.hidden || !currentResults.length) return;
                if (e.key === "ArrowDown") {
                    e.preventDefault();
                    activeIndex = Math.min(activeIndex + 1, currentResults.length - 1);
                    renderResults();
                    resultsEl.querySelector(".is-active")?.scrollIntoView({ block: "nearest" });
                } else if (e.key === "ArrowUp") {
                    e.preventDefault();
                    activeIndex = Math.max(activeIndex - 1, 0);
                    renderResults();
                    resultsEl.querySelector(".is-active")?.scrollIntoView({ block: "nearest" });
                } else if (e.key === "Enter") {
                    e.preventDefault();
                    if (activeIndex >= 0) selectCliente(currentResults[activeIndex]);
                }
            });

            addBtn.addEventListener("click", () => {
                addBtn.hidden = true; addForm.hidden = false;
                resetSearch(); searchInput.focus();
            });
            addForm.querySelector("[data-add-cancel]").addEventListener("click", () => {
                addForm.hidden = true; addBtn.hidden = false; resetSearch();
            });
            addForm.querySelector("[data-add-confirm]").addEventListener("click", async () => {
                const qty = parseInt(addForm.querySelector("[data-add-qty]").value, 10);
                if (!selectedClienteId) { toast("Selecione um cliente", "error"); return; }
                await clientAction(pacoteId, "clients", "POST", { cliente_id: selectedClienteId, qty });
            });
        }
    }

    async function openSwapForm(body, pacoteId, currentClienteId, currentNome, currentCelular) {
        const existing = body.querySelector("[data-swap-form]");
        if (existing) existing.remove();
        const currentLabel = clienteLabel(currentNome, currentCelular);
        const form = document.createElement("div");
        form.className = "rl-client-form rl-swap-form";
        form.dataset.swapForm = "1";
        form.innerHTML = `
            <div class="rl-swap-head">
                Substituir <strong>${escape(currentLabel)}</strong> por um ou
                mais clientes da mesma enquete (a soma das peças precisa
                bater).
            </div>
            <div data-swap-list><div class="rl-swap-loading">Buscando candidatos…</div></div>
            <div class="rl-swap-summary" data-swap-summary hidden></div>
            <div class="rl-swap-actions">
                <button class="cancel" data-swap-cancel>Cancelar</button>
                <button class="primary" data-swap-confirm hidden disabled>Substituir</button>
            </div>
        `;
        const section = body.querySelector(".rl-section:nth-of-type(2)") || body.querySelector(".rl-section");
        section.appendChild(form);
        form.querySelector("[data-swap-cancel]").addEventListener("click", () => form.remove());

        const list = form.querySelector("[data-swap-list]");
        const summary = form.querySelector("[data-swap-summary]");
        const confirmBtn = form.querySelector("[data-swap-confirm]");
        try {
            const resp = await fetch(`/api/dashboard/packages/${pacoteId}/swap-candidates/${currentClienteId}`,
                { credentials: "include" });
            if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
            const data = await resp.json();
            const target = Number(data.target_qty || 0);
            const candidates = Array.isArray(data.candidates) ? data.candidates : [];
            if (!candidates.length) {
                list.innerHTML = `<div class="rl-swap-empty">
                    Nenhum cliente disponível pra substituir (precisa ter voto
                    na enquete com até ${target} peças e não estar em outro pacote).
                </div>`;
                return;
            }
            // Ordena: maior qty primeiro (caso de match direto fica no topo).
            candidates.sort((a, b) => (b.qty || 0) - (a.qty || 0));
            list.innerHTML = candidates.map(c => `
                <label class="rl-swap-candidate" data-swap-row="${c.id}">
                    <input type="checkbox" data-swap-pick="${c.id}" data-qty="${c.qty}">
                    <div class="rl-swap-candidate-info">
                        <div class="name">${escape(c.nome || "?")}</div>
                        <div class="phone">${escape(c.celular || "")}</div>
                    </div>
                    <div class="rl-swap-candidate-qty">${c.qty} peças</div>
                </label>
            `).join("");
            summary.hidden = false;
            confirmBtn.hidden = false;

            const checkboxes = Array.from(list.querySelectorAll("[data-swap-pick]"));
            const refresh = () => {
                const picked = checkboxes.filter(cb => cb.checked);
                const soma = picked.reduce((acc, cb) => acc + Number(cb.dataset.qty || 0), 0);
                summary.textContent = `${soma} de ${target} peças selecionadas`;
                summary.classList.toggle("ok", soma === target);
                summary.classList.toggle("over", soma > target);
                confirmBtn.disabled = !(soma === target);
            };
            checkboxes.forEach(cb => cb.addEventListener("change", refresh));
            refresh();

            confirmBtn.addEventListener("click", async () => {
                const ids = checkboxes.filter(cb => cb.checked).map(cb => cb.dataset.swapPick);
                if (!ids.length) return;
                const labels = checkboxes
                    .filter(cb => cb.checked)
                    .map(cb => {
                        const row = cb.closest("[data-swap-row]");
                        return clienteLabel(
                            row.querySelector(".name").textContent,
                            row.querySelector(".phone").textContent,
                        );
                    });
                const msg = ids.length === 1
                    ? `Substituir ${currentLabel} por ${labels[0]}?`
                    : `Substituir ${currentLabel} por ${ids.length} clientes (${labels.join(", ")})?`;
                if (!await confirmModal(msg, { okLabel: "Substituir" })) return;
                confirmBtn.disabled = true;
                checkboxes.forEach(cb => cb.disabled = true);
                await clientAction(pacoteId, `clients/${currentClienteId}`, "PATCH",
                                   { new_cliente_ids: ids });
            });
        } catch (e) {
            list.innerHTML = `<div class="rl-swap-empty">Erro: ${escape(e.message)}</div>`;
        }
    }

    async function clientAction(pacoteId, path, method, body) {
        try {
            const opts = { method, credentials: "include", headers: { "Content-Type": "application/json" } };
            if (body) opts.body = JSON.stringify(body);
            const resp = await fetch(`/api/dashboard/packages/${pacoteId}/${path}`, opts);
            if (!resp.ok) {
                const e = await resp.json().catch(() => ({ detail: `HTTP ${resp.status}` }));
                throw new Error(e.detail || "Falha");
            }
            const payload = await resp.json();
            toast(clientActionMessage(payload), "success");
            // recarrega modal e lista-raiz
            await open(pacoteId);
            if (window.RaylookReload) window.RaylookReload();
        } catch (err) {
            toast(`Erro: ${err.message}`, "error");
        }
    }

    function clientActionMessage(payload) {
        if (payload.action === "voto_added") return "Cliente adicionado ao pacote";
        if (payload.action === "voto_removed") return "Cliente removido";
        if (payload.action === "pacote_cliente_removed") return "Cliente removido do pacote";
        if (payload.action === "swapped") return "Cliente trocado";
        if (payload.action === "client_marked_paid") return "Pagamento marcado como pago";
        return "OK";
    }

    function messageFor(action, payload) {
        if (action === "advance") return `Avançou para "${payload.new_state}"`;
        if (action === "regress") return `Voltou para "${payload.new_state}"`;
        if (action === "cancel") return "Pacote cancelado";
        return "Ação realizada";
    }

    function clienteLabel(nome, celular) {
        const n = (nome || "").trim() || "cliente";
        const c = (celular || "").trim();
        return c ? `${n} (${c})` : n;
    }

    function escape(s) {
        return String(s == null ? "" : s)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;");
    }

    return { open, close, toast, confirm: confirmModal };
})();

window.RaylookModal = RaylookModal;
