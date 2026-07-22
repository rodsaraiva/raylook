-- deploy/migrations/2026-07-22-system-billing.sql
-- Cria as tabelas de faturamento do sistema. Idempotente (IF NOT EXISTS).
-- Rodar no raylook_raylook-postgres (db raylook, user raylook_owner).
BEGIN;

CREATE TABLE IF NOT EXISTS system_billing_closures (
    month        text PRIMARY KEY,
    qr_count     integer NOT NULL,
    fee_per_qr   numeric NOT NULL,
    total_amount numeric NOT NULL,
    closed_at    timestamptz NOT NULL,
    closed_by    text NOT NULL,
    generated_at timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS system_billing_items (
    id            text PRIMARY KEY DEFAULT gen_random_uuid()::text,
    closure_month text NOT NULL REFERENCES system_billing_closures(month),
    asaas_payment_id text NOT NULL,
    paid_date     timestamptz NOT NULL,
    value         numeric NOT NULL,
    cliente_nome  text,
    pedido_desc   text
);
CREATE INDEX IF NOT EXISTS system_billing_items_month_idx ON system_billing_items(closure_month);

-- PRÉ-CHECK: deve listar as 2 tabelas.
SELECT tablename FROM pg_tables WHERE tablename LIKE 'system_billing%';

COMMIT;
