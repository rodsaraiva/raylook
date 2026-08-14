-- ROLLBACK de 2026-08-14-pac007-1705-milena-esgotado.sql
--
-- Devolve o pedido da MILENA ao PAC007/1705 exatamente como estava antes:
-- venda 'approved', pagamento 'paid', voto 'in', pacote_cliente recriado com o
-- id original, crédito de R$138 removido e totais do pacote de volta a 24/4.
-- Os timestamps originais são restaurados literalmente (não usa now()), pra
-- que o histórico não fique com a data do rollback.
--
-- ATENÇÃO: só roda se o crédito de R$138 ainda estiver disponível. Se a MILENA
-- já gastou o saldo, apagar o crédito deixaria a conta dela negativa — o
-- pré-check aborta nesse caso e a reversão passa a exigir decisão manual
-- (ex.: estornar também o débito que consumiu o crédito).

BEGIN;

-- ---------------------------------------------------------------- pré-checks
DO $$
DECLARE
  v_pcs     int;
  v_venda   text;
  v_pag     text;
  v_voto    text;
  v_credito numeric;
  v_saldo   numeric;
BEGIN
  -- estado pós-migration: 3 clientes no pacote e a linha da MILENA ausente
  SELECT count(*) INTO v_pcs FROM pacote_clientes
   WHERE pacote_id = 'd1a4e0d8-627d-4c5e-85cf-2c3f1988e3ea';
  IF v_pcs <> 3 THEN
    RAISE EXCEPTION 'esperava 3 pacote_clientes (pós-migration), achei %', v_pcs;
  END IF;
  PERFORM 1 FROM pacote_clientes WHERE id = '7c3f4d46-0624-42b8-b975-79639745e135';
  IF FOUND THEN
    RAISE EXCEPTION 'pacote_cliente da MILENA já existe — migration não foi aplicada?';
  END IF;

  SELECT status INTO v_venda FROM vendas WHERE id = '6d1ab292-7ec1-41f8-9975-548f0bd02028';
  SELECT status INTO v_pag   FROM pagamentos WHERE id = 'ac530026-fdb5-4435-8ee4-494da60d7908';
  SELECT status INTO v_voto  FROM votos WHERE id = 'f2947058-1075-4c41-841f-7a13b8a1f9fa';
  IF v_venda IS DISTINCT FROM 'cancelled'
     OR v_pag IS DISTINCT FROM 'cancelled'
     OR v_voto IS DISTINCT FROM 'out' THEN
    RAISE EXCEPTION 'estado inesperado: venda=% pagamento=% voto=%', v_venda, v_pag, v_voto;
  END IF;

  SELECT valor INTO v_credito FROM creditos
   WHERE id = 'ad06b14d-1182-4b43-af80-e7a066e5b7bd';
  IF v_credito IS DISTINCT FROM 138.0 THEN
    RAISE EXCEPTION 'crédito da migration não encontrado (valor=%)', v_credito;
  END IF;

  -- o crédito ainda tem de caber no saldo, senão o rollback negativa a conta
  SELECT COALESCE(SUM(CASE WHEN tipo='credit' THEN valor ELSE -valor END), 0)
    INTO v_saldo FROM creditos
   WHERE cliente_id = '27c44a0c-99c7-4c7f-9c27-c892228e66a3' AND status = 'confirmed';
  IF v_saldo < 138.0 THEN
    RAISE EXCEPTION 'saldo da MILENA (%) < 138 — o crédito já foi gasto, reverter deixaria a conta negativa', v_saldo;
  END IF;
END $$;

-- 1) Recria o pacote_cliente com o id original (antes da venda voltar a
--    apontar pra ele — a FK exige que a linha exista).
INSERT INTO pacote_clientes (
    id, pacote_id, cliente_id, voto_id, produto_id, qty, unit_price, subtotal,
    commission_percent, commission_amount, total_amount, status,
    created_at, updated_at, payment_validated_at, pdf_sent_at, shipped_at)
VALUES ('7c3f4d46-0624-42b8-b975-79639745e135',
        'd1a4e0d8-627d-4c5e-85cf-2c3f1988e3ea',
        '27c44a0c-99c7-4c7f-9c27-c892228e66a3',
        'f2947058-1075-4c41-841f-7a13b8a1f9fa',
        '9148929e-37ab-48a1-858b-ea2b90a5f49a',
        6, 18.0, 108.0, 0, 30.0, 138.0, 'closed',
        '2026-05-17 13:53:05.124044-03'::timestamptz,
        '2026-05-17 13:53:05.124044-03'::timestamptz,
        NULL,
        '2026-05-25 15:41:28.425264-03'::timestamptz,
        NULL);

-- 2) Apaga o crédito ANTES de mexer na venda: creditos.venda_id tem FK pra
--    vendas, e é este o lançamento que some.
DELETE FROM creditos WHERE id = 'ad06b14d-1182-4b43-af80-e7a066e5b7bd';

-- 3) Venda e pagamento de volta ao estado original (a FK ON DELETE SET NULL
--    zerou pacote_cliente_id quando a linha foi apagada).
UPDATE vendas SET
    status            = 'approved',
    pacote_cliente_id = '7c3f4d46-0624-42b8-b975-79639745e135',
    updated_at        = '2026-05-17 14:03:39.632667-03'::timestamptz
 WHERE id = '6d1ab292-7ec1-41f8-9975-548f0bd02028';

UPDATE pagamentos SET
    status     = 'paid',
    updated_at = '2026-05-17 14:50:34.817207-03'::timestamptz
 WHERE id = 'ac530026-fdb5-4435-8ee4-494da60d7908';

-- 4) Voto de volta pra 'in'.
UPDATE votos SET
    status     = 'in',
    updated_at = '2026-05-17 13:53:05.124044-03'::timestamptz
 WHERE id = 'f2947058-1075-4c41-841f-7a13b8a1f9fa';

-- 5) Pacote de volta a 24/4, sem motivo. shipped_at nunca foi tocado.
UPDATE pacotes SET
    total_qty          = 24,
    participants_count = 4,
    capacidade_total   = 24,
    cancel_reason      = NULL,
    updated_at         = '2026-05-18 14:26:23.63374-03'::timestamptz
 WHERE id = 'd1a4e0d8-627d-4c5e-85cf-2c3f1988e3ea';

-- --------------------------------------------------------------- pós-checks
DO $$
DECLARE
  v_pcs int; v_shipped int; v_paid int; v_saldo numeric; v_qty int; v_parts int;
BEGIN
  SELECT count(*), count(*) FILTER (WHERE shipped_at IS NOT NULL)
    INTO v_pcs, v_shipped FROM pacote_clientes
   WHERE pacote_id = 'd1a4e0d8-627d-4c5e-85cf-2c3f1988e3ea';
  IF v_pcs <> 4 OR v_shipped <> 1 THEN
    RAISE EXCEPTION 'pós-check: esperava 4 clientes com 1 enviada, achei %/%', v_shipped, v_pcs;
  END IF;

  SELECT count(*) INTO v_paid FROM pagamentos p
    JOIN vendas v ON v.id = p.venda_id
   WHERE v.pacote_id = 'd1a4e0d8-627d-4c5e-85cf-2c3f1988e3ea'
     AND v.status = 'approved' AND p.status = 'paid';
  IF v_paid <> 4 THEN
    RAISE EXCEPTION 'pós-check: esperava 4 vendas approved/paid, achei %', v_paid;
  END IF;

  SELECT COALESCE(SUM(CASE WHEN tipo='credit' THEN valor ELSE -valor END), 0)
    INTO v_saldo FROM creditos
   WHERE cliente_id = '27c44a0c-99c7-4c7f-9c27-c892228e66a3' AND status = 'confirmed';
  IF v_saldo <> 0.0 THEN
    RAISE EXCEPTION 'pós-check: saldo da MILENA deveria voltar a 0, está %', v_saldo;
  END IF;

  SELECT total_qty, participants_count INTO v_qty, v_parts FROM pacotes
   WHERE id = 'd1a4e0d8-627d-4c5e-85cf-2c3f1988e3ea';
  IF v_qty <> 24 OR v_parts <> 4 THEN
    RAISE EXCEPTION 'pós-check: totais do pacote = %/%', v_qty, v_parts;
  END IF;
END $$;

COMMIT;
