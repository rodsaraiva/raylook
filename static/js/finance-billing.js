/* Aba Financeiro — Sistema (faturamento QR pago × taxa Asaas).
 * Carregamento é preguiçoso: só busca dados quando a view abre
 * (financeSetView em finance.js chama window.financeBillingRefresh),
 * nunca no DOMContentLoaded — a GET pagina ~1400 pagamentos no Asaas
 * (~7s) e não deve disparar em toda carga do dashboard. */
(function () {
    "use strict";

    const $ = (id) => document.getElementById(id);
    const money = (v) => "R$ " + Number(v || 0).toLocaleString("pt-BR", { minimumFractionDigits: 2 });
    const fmtDate = (s) => (s ? String(s).slice(0, 16).replace("T", " ") : "—");

    let current = null;
    let tab = "extrato";
    let loading = false;

    function monthOptions() {
        const now = new Date(), opts = [];
        for (let i = 0; i < 6; i++) {
            const d = new Date(now.getFullYear(), now.getMonth() - i, 1);
            opts.push(`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`);
        }
        return opts;
    }

    async function load(month) {
        if (!month || loading) return;
        loading = true;
        $("billing-body").innerHTML = `<div class="empty-state">Carregando extrato do Asaas…</div>`;
        $("billing-close").disabled = true;
        try {
            const r = await fetch(`/api/dashboard/system-billing?month=${month}`, { credentials: "same-origin" });
            if (!r.ok) throw new Error(`HTTP ${r.status}`);
            current = await r.json();
            render();
        } catch (err) {
            current = null;
            $("billing-body").innerHTML = `<div class="empty-state">Falha ao carregar faturamento (Asaas indisponível?). Troque o mês ou tente de novo.</div>`;
        } finally {
            loading = false;
            $("billing-close").disabled = false;
        }
    }

    function render() {
        if (!current) return;
        $("billing-qr").textContent = current.qr_count;
        $("billing-total").textContent = money(current.total_amount);
        $("billing-fee").textContent = `${current.qr_count} × ${money(current.fee_per_qr)}`;
        const fc = $("fin-count-billing");
        if (fc) fc.textContent = current.qr_count;
        const rec = current.reconciliation || { paid_not_received: [], received_no_link: [] };
        const dCount = rec.paid_not_received.length + rec.received_no_link.length;
        $("billing-diverg").textContent = dCount ? `${dCount} ⚠` : "0";
        const st = $("billing-status");
        st.textContent = current.status === "closed" ? "Fechado ✓" : "Aberto";
        st.className = "badge " + current.status;
        const closeBtn = $("billing-close");
        closeBtn.hidden = window.currentRole !== "admin";
        closeBtn.style.display = current.status === "closed" ? "none" : "";
        renderBody(rec);
    }

    function renderBody(rec) {
        const b = $("billing-body");
        if (tab === "extrato") {
            b.innerHTML = table(
                ["Pago em", "Cliente", "Pedido", "Recebido", "Asaas", "Taxa"],
                current.items.map((i) => [
                    fmtDate(i.paid_at), i.cliente_nome || "—", i.pedido_desc || "—",
                    money(i.value), `<span class="lnk">${i.asaas_payment_id}</span>`,
                    `<span class="fee">${money(current.fee_per_qr)}</span>`,
                ]));
        } else if (tab === "recon") {
            const rows = rec.paid_not_received.map((r) => ["Paga no sistema, não no Asaas", r.asaas_payment_id, "não cobrada"])
                .concat(rec.received_no_link.map((r) => ["QR pago sem vínculo no banco", r.asaas_payment_id, "revisar"]));
            b.innerHTML = rows.length ? table(["Situação", "Asaas", "Efeito"], rows)
                : `<div class="empty-state">Sem divergências neste mês ✓</div>`;
        } else {
            b.innerHTML = table(["Mês", "QR pagos", "Fatura", "Fechado em", "Por"],
                (current.closures || []).map((c) => [c.month, c.qr_count, money(c.total_amount), fmtDate(c.closed_at), c.closed_by]));
        }
    }

    const table = (head, rows) =>
        `<table><thead><tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>` +
        (rows.length ? rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("")
            : `<tr><td colspan="${head.length}"><div class="empty-state">Sem dados</div></td></tr>`) +
        `</tbody></table>`;

    function init() {
        const sel = $("billing-month");
        if (!sel) return;
        sel.innerHTML = monthOptions().map((m) => `<option value="${m}">${m}</option>`).join("");
        sel.onchange = () => load(sel.value);
        $("billing-export").onclick = () =>
            window.open(`/api/dashboard/system-billing/export?month=${sel.value}`, "_blank");
        $("billing-close").onclick = async () => {
            if (!confirm(`Fechar ${sel.value}? A fatura fica imutável.`)) return;
            const r = await fetch(`/api/dashboard/system-billing/close?month=${sel.value}`, {
                method: "POST", credentials: "same-origin",
            });
            if (r.status === 409) return alert("Mês já fechado.");
            if (r.status === 403) return alert("Apenas admin pode fechar.");
            load(sel.value);
        };
        document.querySelectorAll(".billing-tab").forEach((t) =>
            (t.onclick = () => {
                document.querySelectorAll(".billing-tab").forEach((x) => x.classList.remove("active"));
                t.classList.add("active");
                tab = t.dataset.tab;
                if (current) renderBody(current.reconciliation || {});
            }));
        // Sem load() aqui de propósito — ver comentário no topo do arquivo.
    }

    // Chamado por finance.js (refreshAll) quando a view "billing" abre/reabre.
    window.financeBillingRefresh = function () {
        const sel = $("billing-month");
        if (sel && sel.value) load(sel.value);
    };

    window.addEventListener("DOMContentLoaded", init);
})();
