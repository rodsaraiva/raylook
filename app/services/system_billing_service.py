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


def _next_month_prefix(month: str) -> str:
    y, m = int(month[:4]), int(month[5:7])
    y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return f"{y:04d}-{m:02d}-01"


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


def get_reconciliation(month: str, qr: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    if qr is None:
        qr = _fetch_paid_qr(month)
    sb = _client()
    received_ids = [p["id"] for p in qr]
    received_set = set(received_ids)

    # Quais ids recebidos têm vínculo em pagamentos
    linked: set = set()
    for i in range(0, len(received_ids), 200):
        for r in sb.select_all("pagamentos", columns="provider_payment_id",
                filters=[("provider_payment_id", "in", received_ids[i:i+200])]) or []:
            if r.get("provider_payment_id"):
                linked.add(r["provider_payment_id"])
    received_no_link = [
        {"asaas_payment_id": p["id"], "value": float(p.get("value") or 0)}
        for p in qr if p["id"] not in linked
    ]

    # Banco paid no mês, com QR, mas ausente na lista de recebidos do Asaas
    ge = _month_range(month)[0]
    lt = _next_month_prefix(month)
    paid_rows = sb.select_all("pagamentos",
        columns="id,provider_payment_id,paid_at",
        filters=[("status", "eq", "paid"), ("paid_at", "gte", ge), ("paid_at", "lt", lt)]) or []
    paid_not_received = [
        {"pagamento_id": r["id"], "asaas_payment_id": r["provider_payment_id"]}
        for r in paid_rows
        if r.get("provider_payment_id")
        and _ym(r.get("paid_at")) == month
        and r["provider_payment_id"] not in received_set
    ]
    return {"paid_not_received": paid_not_received, "received_no_link": received_no_link}


def _get_closure(month: str) -> Optional[Dict[str, Any]]:
    rows = _client().select_all("system_billing_closures",
        filters=[("month", "eq", month)]) or []
    return rows[0] if rows else None


def _list_closures() -> List[Dict[str, Any]]:
    rows = _client().select_all("system_billing_closures",
        columns="month,qr_count,total_amount,closed_at,closed_by", order="month.desc") or []
    return rows


def _from_snapshot(month: str, closure: Dict[str, Any]) -> Dict[str, Any]:
    items = _client().select_all("system_billing_items",
        columns="asaas_payment_id,paid_date,value,cliente_nome,pedido_desc",
        filters=[("closure_month", "eq", month)], order="paid_date.desc") or []
    return {
        "month": month, "status": "closed",
        "qr_count": int(closure.get("qr_count") or 0),
        "fee_per_qr": float(closure.get("fee_per_qr") or 0),
        "total_amount": float(closure.get("total_amount") or 0),
        "items": [{"paid_at": i.get("paid_date"), "asaas_payment_id": i["asaas_payment_id"],
                   "value": float(i.get("value") or 0), "cliente_nome": i.get("cliente_nome"),
                   "pedido_desc": i.get("pedido_desc")} for i in items],
        "reconciliation": {"paid_not_received": [], "received_no_link": []},
        "closures": _list_closures(),
    }


def close_month(month: str, by: str) -> Dict[str, Any]:
    from datetime import datetime, timezone
    if _get_closure(month):
        raise ValueError(f"mês {month} já foi fechado")
    qr = _fetch_paid_qr(month)
    items = _enrich(qr)
    fee = fee_per_qr()
    now = datetime.now(timezone.utc).isoformat()
    sb = _client()
    sb.insert("system_billing_closures", {
        "month": month, "qr_count": len(qr), "fee_per_qr": fee,
        "total_amount": round(len(qr) * fee, 2), "closed_at": now,
        "closed_by": by, "generated_at": now,
    })
    for it in items:
        sb.insert("system_billing_items", {
            "closure_month": month, "asaas_payment_id": it["asaas_payment_id"],
            "paid_date": it["paid_at"] or now, "value": it["value"],
            "cliente_nome": it.get("cliente_nome"), "pedido_desc": it.get("pedido_desc"),
        })
    return _from_snapshot(month, _get_closure(month))


def get_month(month: str) -> Dict[str, Any]:
    closure = _get_closure(month)
    if closure:
        return _from_snapshot(month, closure)
    qr = _fetch_paid_qr(month)
    fee = fee_per_qr()
    return {
        "month": month,
        "status": "open",
        "qr_count": len(qr),
        "fee_per_qr": fee,
        "total_amount": round(len(qr) * fee, 2),
        "items": _enrich(qr),
        "reconciliation": get_reconciliation(month, qr),
        "closures": _list_closures(),
    }
