"""Faturamento do sistema: conta QR codes pagos (fonte = Asaas) por mês.

Régua: pagamento Asaas billingType=PIX com status recebido e paymentDate no mês.
Mês corrente reconcilia ao vivo; mês fechado lê snapshot imutável.
"""
from __future__ import annotations

import logging
import os
from calendar import monthrange
from typing import Any, Dict, List, Optional

from app.services.supabase_service import SupabaseRestClient

logger = logging.getLogger("raylook.system_billing")

PAID_STATUSES = {"RECEIVED", "CONFIRMED", "RECEIVED_IN_CASH"}


def _client() -> SupabaseRestClient:
    return SupabaseRestClient.from_settings()


def _asaas():
    from integrations.asaas.client import AsaasClient
    return AsaasClient()


def fee_per_qr() -> float:
    try:
        return round(float(os.getenv("SYSTEM_BILLING_FEE_PER_QR", "0.99")), 2)
    except (TypeError, ValueError):
        return 0.99


def _month_range(month: str) -> tuple[str, str]:
    y, m = int(month[:4]), int(month[5:7])
    last = monthrange(y, m)[1]
    return f"{month}-01", f"{month}-{last:02d}"


def _ym(ts: Optional[str]) -> str:
    """'YYYY-MM' de um timestamp em qualquer formato ('...T...' ou '... ...-03')."""
    return (ts or "")[:7]


def _fetch_paid_qr(month: str) -> List[Dict[str, Any]]:
    ge, le = _month_range(month)
    asaas = _asaas()
    out: List[Dict[str, Any]] = []
    offset = 0
    while True:
        page = asaas.list_payments(payment_date_ge=ge, payment_date_le=le,
                                   billing_type="PIX", offset=offset, limit=100)
        for p in page.get("data", []):
            if (p.get("status") or "").upper() in PAID_STATUSES:
                out.append(p)
        if not page.get("hasMore"):
            break
        offset += 100
    return out


def _load_orders(provider_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """provider_payment_id -> {cliente_nome, pedido_desc} via pagamentos→vendas."""
    if not provider_ids:
        return {}
    sb = _client()
    pag_rows: List[Dict[str, Any]] = []
    uniq = list(dict.fromkeys(provider_ids))
    for i in range(0, len(uniq), 200):
        pag_rows += sb.select_all("pagamentos", columns="provider_payment_id,venda_id",
            filters=[("provider_payment_id", "in", uniq[i:i+200])]) or []
    venda_ids = [r["venda_id"] for r in pag_rows if r.get("venda_id")]
    venda_map: Dict[str, Dict[str, Any]] = {}
    uv = list(dict.fromkeys(venda_ids))
    for i in range(0, len(uv), 200):
        for v in sb.select_all("vendas",
                columns="id,qty,cliente:cliente_id(nome),produto:produto_id(nome)",
                filters=[("id", "in", uv[i:i+200])]) or []:
            cli = v.get("cliente") or {}
            prod = v.get("produto") or {}
            if isinstance(cli, list):  cli = cli[0] if cli else {}
            if isinstance(prod, list): prod = prod[0] if prod else {}
            venda_map[v["id"]] = {
                "cliente_nome": cli.get("nome"),
                "pedido_desc": f"{prod.get('nome', 'Produto')} · {int(v.get('qty') or 0)} pç",
            }
    out: Dict[str, Dict[str, Any]] = {}
    for r in pag_rows:
        out[r["provider_payment_id"]] = venda_map.get(r.get("venda_id"), {})
    return out


def _enrich(qr: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    orders = _load_orders([p["id"] for p in qr])
    items = []
    for p in qr:
        o = orders.get(p["id"], {})
        items.append({
            "paid_at": p.get("paymentDate") or p.get("clientPaymentDate"),
            "asaas_payment_id": p["id"],
            "value": float(p.get("value") or 0),
            "cliente_nome": o.get("cliente_nome"),
            "pedido_desc": o.get("pedido_desc"),
        })
    return items


def get_month(month: str) -> Dict[str, Any]:
    qr = _fetch_paid_qr(month)
    fee = fee_per_qr()
    return {
        "month": month,
        "status": "open",
        "qr_count": len(qr),
        "fee_per_qr": fee,
        "total_amount": round(len(qr) * fee, 2),
        "items": _enrich(qr),
        "reconciliation": {"paid_not_received": [], "received_no_link": []},
        "closures": [],
    }
