# tests/unit/test_system_billing_schema.py
from app.services.sqlite_service import SQLiteRestClient


def test_billing_tables_exist_and_accept_rows(tmp_path):
    c = SQLiteRestClient(db_path=str(tmp_path / "t.db"))
    c.insert("system_billing_closures", {
        "month": "2026-06", "qr_count": 1656, "fee_per_qr": 0.99,
        "total_amount": 1639.44, "closed_at": "2026-07-01T08:00:00Z",
        "closed_by": "admin", "generated_at": "2026-07-01T08:00:00Z",
    })
    c.insert("system_billing_items", {
        "closure_month": "2026-06", "asaas_payment_id": "pay_x",
        "paid_date": "2026-06-15T00:00:00Z", "value": 213.0,
        "cliente_nome": "Ana R.", "pedido_desc": "Vestido · 3 pç",
    })
    rows = c.select_all("system_billing_items", filters=[("closure_month", "eq", "2026-06")])
    assert len(rows) == 1 and rows[0]["asaas_payment_id"] == "pay_x"
