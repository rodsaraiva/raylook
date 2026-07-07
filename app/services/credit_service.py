"""Ledger de créditos do cliente.

Lançamentos:
  - credit (confirmed): gerado no cancelamento de pacote pago.
  - debit (pending):    reserva ao gerar PIX com crédito; abate o saldo disponível.
  - debit (confirmed):  abate efetivo (PIX pago ou cobertura total sem PIX).

Saldo = SUM(credit confirmed) − SUM(debit confirmed) − SUM(debit pending). Fonte única de verdade.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.services.supabase_service import SupabaseRestClient

logger = logging.getLogger("raylook.credit")


def _client() -> SupabaseRestClient:
    return SupabaseRestClient.from_settings()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_embed(value: Any) -> Dict[str, Any]:
    if isinstance(value, list):
        return value[0] if value else {}
    return value or {}


def get_balance(cliente_id: str) -> float:
    sb = _client()
    rows = sb.select_all(
        "creditos",
        columns="tipo,valor,status",
        filters=[("cliente_id", "eq", cliente_id),
                 ("status", "in", ["confirmed", "pending"])],
    )
    total = 0.0
    for r in rows or []:
        v = float(r.get("valor") or 0)
        if r.get("tipo") == "credit":
            if r.get("status") == "confirmed":   # créditos só contam confirmados
                total += v
        else:                                    # débito: pending E confirmed reservam/abatem
            total -= v
    return round(total, 2)


def get_ledger(cliente_id: str) -> List[Dict[str, Any]]:
    sb = _client()
    rows = sb.select_all(
        "creditos",
        columns="id,tipo,status,valor,pacote_id,venda_id,pagamento_id,descricao,created_at",
        filters=[("cliente_id", "eq", cliente_id)],
        order="created_at.desc",
    )
    return rows or []


def list_balances() -> List[Dict[str, Any]]:
    sb = _client()
    rows = sb.select_all(
        "creditos",
        columns="cliente_id,tipo,valor,status,cliente:cliente_id(nome,celular)",
        filters=[("status", "in", ["confirmed", "pending"])],
    )
    agg: Dict[str, Dict[str, Any]] = {}
    for r in rows or []:
        cid = r.get("cliente_id")
        if not cid:
            continue
        cliente = _normalize_embed(r.get("cliente"))
        entry = agg.setdefault(cid, {
            "cliente_id": cid,
            "nome": cliente.get("nome") or "",
            "celular": cliente.get("celular") or "",
            "saldo": 0.0,
        })
        v = float(r.get("valor") or 0)
        if r.get("tipo") == "credit":
            entry["saldo"] += v if r.get("status") == "confirmed" else 0.0
        else:
            entry["saldo"] -= v
    result = [
        {**e, "saldo": round(e["saldo"], 2)}
        for e in agg.values()
        if round(e["saldo"], 2) > 0
    ]
    result.sort(key=lambda e: e["saldo"], reverse=True)
    return result


def add_credit(
    cliente_id: str,
    valor: float,
    *,
    pacote_id: Optional[str] = None,
    venda_id: Optional[str] = None,
    descricao: Optional[str] = None,
    created_by: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    valor = round(float(valor), 2)
    if valor <= 0:
        return None
    sb = _client()
    if venda_id:
        existing = sb.select(
            "creditos",
            columns="id,cliente_id,tipo,status,valor,pacote_id,venda_id,descricao,created_at",
            filters=[("venda_id", "eq", venda_id), ("tipo", "eq", "credit"),
                     ("cliente_id", "eq", cliente_id)],
            limit=1,
        )
        if isinstance(existing, list) and existing:
            return existing[0]
    payload = {
        "cliente_id": cliente_id, "tipo": "credit", "status": "confirmed",
        "valor": valor, "pacote_id": pacote_id, "venda_id": venda_id,
        "descricao": descricao, "created_by": created_by, "created_at": _now_iso(),
    }
    rows = sb.insert("creditos", {k: v for k, v in payload.items() if v is not None})
    logger.info("credit_service: crédito +%.2f cliente=%s venda=%s", valor, cliente_id, venda_id)
    return rows[0] if rows else None


def remove_credit(
    cliente_id: str,
    valor: float,
    *,
    descricao: Optional[str] = None,
    created_by: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Débito manual (admin) — abate do saldo, travando no saldo atual.
    Nunca negativa. Retorna a linha inserida, ou None se valor inválido."""
    valor = round(float(valor), 2)
    if valor <= 0:
        return None
    saldo = get_balance(cliente_id)
    if valor > saldo:
        raise ValueError(f"saldo insuficiente (disponível: R$ {saldo:.2f})")
    sb = _client()
    payload = {
        "cliente_id": cliente_id, "tipo": "debit", "status": "confirmed",
        "valor": valor, "descricao": descricao, "created_by": created_by,
        "created_at": _now_iso(),
    }
    rows = sb.insert("creditos", {k: v for k, v in payload.items() if v is not None})
    logger.info("credit_service: débito manual -%.2f cliente=%s by=%s", valor, cliente_id, created_by)
    return rows[0] if rows else None


def _existing_debit(
    sb: SupabaseRestClient,
    pagamento_id: Optional[str],
    asaas_payment_id: Optional[str],
) -> Optional[Dict[str, Any]]:
    filters = [("tipo", "eq", "debit")]
    if pagamento_id:
        filters.append(("pagamento_id", "eq", pagamento_id))
    elif asaas_payment_id:
        filters.append(("asaas_payment_id", "eq", asaas_payment_id))
    else:
        raise ValueError("pagamento_id ou asaas_payment_id obrigatório")
    rows = sb.select("creditos", columns="id", filters=filters, limit=1)
    return rows[0] if isinstance(rows, list) and rows else None


def get_applied_credit(pagamento_id: str) -> float:
    """Valor do débito (pending ou confirmed) vinculado a pagamento_id, ou 0.0."""
    sb = _client()
    found = _existing_debit(sb, pagamento_id, None)
    if not found:
        return 0.0
    rows = sb.select("creditos", columns="valor", filters=[("id", "eq", found["id"])], limit=1)
    return float(rows[0].get("valor") or 0) if isinstance(rows, list) and rows else 0.0


def get_applied_credit_by_asaas(asaas_payment_id: str) -> float:
    """Valor do débito (pending ou confirmed) vinculado a asaas_payment_id, ou 0.0."""
    sb = _client()
    found = _existing_debit(sb, None, asaas_payment_id)
    if not found:
        return 0.0
    rows = sb.select("creditos", columns="valor", filters=[("id", "eq", found["id"])], limit=1)
    return float(rows[0].get("valor") or 0) if isinstance(rows, list) and rows else 0.0


def _add_debit(
    cliente_id: str,
    valor: float,
    *,
    status: str,
    pagamento_id: Optional[str] = None,
    asaas_payment_id: Optional[str] = None,
    descricao: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    valor = round(float(valor), 2)
    if valor <= 0:
        return None
    sb = _client()
    found = _existing_debit(sb, pagamento_id, asaas_payment_id)
    if found:
        return found
    payload = {
        "cliente_id": cliente_id, "tipo": "debit", "status": status,
        "valor": valor, "pagamento_id": pagamento_id,
        "asaas_payment_id": asaas_payment_id, "descricao": descricao,
        "created_at": _now_iso(),
    }
    rows = sb.insert("creditos", {k: v for k, v in payload.items() if v is not None})
    return rows[0] if rows else None


def add_pending_debit(
    cliente_id: str,
    valor: float,
    *,
    pagamento_id: Optional[str] = None,
    asaas_payment_id: Optional[str] = None,
    descricao: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    return _add_debit(cliente_id, valor, status="pending",
                      pagamento_id=pagamento_id, asaas_payment_id=asaas_payment_id, descricao=descricao)


def add_confirmed_debit(
    cliente_id: str,
    valor: float,
    *,
    pagamento_id: Optional[str] = None,
    asaas_payment_id: Optional[str] = None,
    descricao: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    return _add_debit(cliente_id, valor, status="confirmed",
                      pagamento_id=pagamento_id, asaas_payment_id=asaas_payment_id, descricao=descricao)


def remove_pending_debit(*, pagamento_id: Optional[str] = None, asaas_payment_id: Optional[str] = None) -> int:
    """Remove débito(s) PENDING pela chave (nunca toca em confirmed). Retorna nº removido."""
    sb = _client()
    filters: List[Any] = [("tipo", "eq", "debit"), ("status", "eq", "pending")]
    if pagamento_id:
        filters.append(("pagamento_id", "eq", pagamento_id))
    elif asaas_payment_id:
        filters.append(("asaas_payment_id", "eq", asaas_payment_id))
    else:
        raise ValueError("pagamento_id ou asaas_payment_id obrigatório")
    removed = sb.delete("creditos", filters=filters)
    logger.info("credit_service: removidos %s débito(s) pending pagamento=%s asaas=%s",
                removed, pagamento_id, asaas_payment_id)
    return removed if isinstance(removed, int) else 0


def confirm_debit(*, pagamento_id: Optional[str] = None, asaas_payment_id: Optional[str] = None) -> None:
    sb = _client()
    filters = [("tipo", "eq", "debit"), ("status", "eq", "pending")]
    if pagamento_id:
        filters.append(("pagamento_id", "eq", pagamento_id))
    elif asaas_payment_id:
        filters.append(("asaas_payment_id", "eq", asaas_payment_id))
    else:
        raise ValueError("pagamento_id ou asaas_payment_id obrigatório")
    sb.update("creditos", {"status": "confirmed"}, filters=filters)
    logger.info("credit_service: débito confirmado pagamento=%s asaas=%s", pagamento_id, asaas_payment_id)
