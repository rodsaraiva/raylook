"""Faturamento do sistema — extrato de QR pagos, fechamento e export CSV."""
from __future__ import annotations

import csv
import io

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from app.services import system_billing_service as svc

router = APIRouter(prefix="/api/dashboard/system-billing", tags=["system-billing"])


def _role(request: Request) -> str:
    return getattr(request.state, "role", None) or "admin"


@router.get("")
def get_month(month: str):
    if not month or len(month) != 7:
        raise HTTPException(400, "month inválido (use YYYY-MM)")
    return svc.get_month(month)


@router.post("/close")
def close_month(month: str, request: Request):
    if _role(request) != "admin":
        raise HTTPException(403, "apenas admin pode fechar o mês")
    if not month or len(month) != 7:
        raise HTTPException(400, "month inválido (use YYYY-MM)")
    try:
        return svc.close_month(month, by=_role(request))
    except ValueError as e:
        raise HTTPException(409, str(e))


@router.get("/export")
def export_csv(month: str):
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
