"""Faturamento do sistema — extrato de QR pagos, fechamento e export CSV.

Feature em HOMOLOGAÇÃO: só o role `test` acessa (via auth_service.is_staging_user).
Quando sair de homologação, trocar `_require_staging` pelo gate de admin.
"""
from __future__ import annotations

import csv
import io

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from app.services import auth_service as _auth
from app.services import system_billing_service as svc

router = APIRouter(prefix="/api/dashboard/system-billing", tags=["system-billing"])


def _role(request: Request) -> str:
    # Fail-closed: sem role no state (não autenticado) → "" → gate nega.
    return getattr(request.state, "role", None) or ""


def _require_staging(request: Request) -> str:
    role = _role(request)
    if not _auth.is_staging_user(role):
        raise HTTPException(403, "Carteira em homologação — acesso restrito ao usuário de teste")
    return role


@router.get("")
def get_month(month: str, request: Request):
    _require_staging(request)
    if not month or len(month) != 7:
        raise HTTPException(400, "month inválido (use YYYY-MM)")
    return svc.get_month(month)


@router.post("/close")
def close_month(month: str, request: Request):
    role = _require_staging(request)
    if not month or len(month) != 7:
        raise HTTPException(400, "month inválido (use YYYY-MM)")
    try:
        return svc.close_month(month, by=role)
    except ValueError as e:
        raise HTTPException(409, str(e))


@router.get("/export")
def export_csv(month: str, request: Request):
    _require_staging(request)
    data = svc.get_month(month)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["pago_em", "asaas_payment_id", "valor_recebido", "cliente", "pedido", "taxa"])
    fee = data["fee_per_qr"]
    for i in data["items"]:
        w.writerow([i.get("paid_at"), i["asaas_payment_id"], i["value"],
                    i.get("cliente_nome") or "", i.get("pedido_desc") or "", fee])
    buf.seek(0)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="faturamento-{month}.csv"'})
