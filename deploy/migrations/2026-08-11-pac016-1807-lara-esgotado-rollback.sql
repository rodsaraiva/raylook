-- ROLLBACK de 2026-08-11-pac016-1807-lara-esgotado.sql
--
-- Devolve o pedido da Lara ao PAC016/1807 exatamente como estava antes:
-- venda 'approved', pagamento 'paid', voto 'in', pacote_cliente recriado com o
-- id original, crédito de R$120 removido e totais do pacote de volta a 24/6.
-- Os timestamps originais são restaurados literalmente (não usa now()), pra
-- que o histórico não fique com a data do rollback.
--
-- ATENÇÃO: só roda se o crédito de R$120 ainda estiver disponível. Se a Lara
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
  -- estado pós-migration: 5 clientes no pacote e a linha da Lara ausente
  SELECT count(*) INTO v_pcs FROM pacote_clientes
   WHERE pacote_id = '3abca42f-2c5e-4859-9595-3a823bcebee5';
  IF v_pcs <> 5 THEN
    RAISE EXCEPTION 'esperava 5 pacote_clientes (pós-migration), achei %', v_pcs;
  END IF;
  PERFORM 1 FROM pacote_clientes WHERE id = '05a31c2b-edb2-4650-9f15-406f1144cd81';
  IF FOUND THEN
    RAISE EXCEPTION 'pacote_cliente da Lara já existe — migration não foi aplicada?';
  END IF;

  SELECT status INTO v_venda FROM vendas WHERE id = '133831ce-cd43-4839-9f2b-1f006675f4a0';
  SELECT status INTO v_pag   FROM pagamentos WHERE id = '925a628a-df0c-4b66-badc-82bc293384a1';
  SELECT status INTO v_voto  FROM votos WHERE id = '07bf5ffb-1c1c-428d-9ac6-1e3f938aa692';
  IF v_venda IS DISTINCT FROM 'cancelled'
     OR v_pag IS DISTINCT FROM 'cancelled'
     OR v_voto IS DISTINCT FROM 'out' THEN
    RAISE EXCEPTION 'estado inesperado: venda=% pagamento=% voto=%', v_venda, v_pag, v_voto;
  END IF;

  SELECT valor INTO v_credito FROM creditos
   WHERE id = '3392f2c0-95b8-4e6f-b7bd-ce4487165a83';
  IF v_credito IS DISTINCT FROM 120.0 THEN
    RAISE EXCEPTION 'crédito da migration não encontrado (valor=%)', v_credito;
  END IF;

  -- o crédito ainda tem de caber no saldo, senão o rollback negativa a conta
  SELECT COALESCE(SUM(CASE WHEN tipo='credit' THEN valor ELSE -valor END), 0)
    INTO v_saldo FROM creditos
   WHERE cliente_id = 'f14870f7-236f-4fb2-a64c-a9baa3c97775' AND status = 'confirmed';
  IF v_saldo < 120.0 THEN
    RAISE EXCEPTION 'saldo da Lara (%) < 120 — o crédito já foi gasto, reverter deixaria a conta negativa', v_saldo;
  END IF;
END $$;

-- 1) Recria o pacote_cliente com o id original (antes da venda voltar a
--    apontar pra ele — a FK exige que a linha exista).
INSERT INTO pacote_clientes (
    id, pacote_id, cliente_id, voto_id, produto_id, qty, unit_price, subtotal,
    commission_percent, commission_amount, total_amount, status,
    created_at, updated_at, payment_validated_at, pdf_sent_at, shipped_at)
VALUES ('05a31c2b-edb2-4650-9f15-406f1144cd81',
        '3abca42f-2c5e-4859-9595-3a823bcebee5',
        'f14870f7-236f-4fb2-a64c-a9baa3c97775',
        '07bf5ffb-1c1c-428d-9ac6-1e3f938aa692',
        'dcaf0234-be40-49cd-a56e-053f9d49c6d5',
        4, 25.0, 100.0, 0, 20.0, 120.0, 'closed',
        '2026-07-18 18:51:04.683311-03'::timestamptz,
        '2026-07-18 18:51:04.683311-03'::timestamptz,
        NULL,
        '2026-07-23 07:33:48.933931-03'::timestamptz,
        NULL);

-- 2) Apaga o crédito ANTES de mexer na venda: creditos.venda_id tem FK pra
--    vendas, e é este o lançamento que some.
DELETE FROM creditos WHERE id = '3392f2c0-95b8-4e6f-b7bd-ce4487165a83';

-- 3) Venda e pagamento de volta ao estado original (a FK ON DELETE SET NULL
--    zerou pacote_cliente_id quando a linha foi apagada).
UPDATE vendas SET
    status            = 'approved',
    pacote_cliente_id = '05a31c2b-edb2-4650-9f15-406f1144cd81',
    updated_at        = '2026-07-18 18:58:09.976776-03'::timestamptz
 WHERE id = '133831ce-cd43-4839-9f2b-1f006675f4a0';

UPDATE pagamentos SET
    status     = 'paid',
    updated_at = '2026-07-18 20:32:50.752365-03'::timestamptz
 WHERE id = '925a628a-df0c-4b66-badc-82bc293384a1';

-- 4) Voto de volta pra 'in'.
UPDATE votos SET
    status     = 'in',
    updated_at = '2026-07-18 18:51:04.683311-03'::timestamptz
 WHERE id = '07bf5ffb-1c1c-428d-9ac6-1e3f938aa692';

-- 5) Pacote de volta a 24/6, sem motivo e sem envio fechado.
UPDATE pacotes SET
    total_qty          = 24,
    participants_count = 6,
    capacidade_total   = 24,
    cancel_reason      = NULL,
    shipped_at         = NULL,
    shipped_by         = NULL,
    updated_at         = '2026-07-18 18:51:04.705479-03'::timestamptz
 WHERE id = '3abca42f-2c5e-4859-9595-3a823bcebee5';

-- --------------------------------------------------------------- pós-checks
DO $$
DECLARE
  v_pcs int; v_shipped int; v_paid int; v_saldo numeric; v_qty int; v_parts int;
BEGIN
  SELECT count(*), count(*) FILTER (WHERE shipped_at IS NOT NULL)
    INTO v_pcs, v_shipped FROM pacote_clientes
   WHERE pacote_id = '3abca42f-2c5e-4859-9595-3a823bcebee5';
  IF v_pcs <> 6 OR v_shipped <> 5 THEN
    RAISE EXCEPTION 'pós-check: esperava 6 clientes com 5 enviados, achei %/%', v_shipped, v_pcs;
  END IF;

  SELECT count(*) INTO v_paid FROM pagamentos p
    JOIN vendas v ON v.id = p.venda_id
   WHERE v.pacote_id = '3abca42f-2c5e-4859-9595-3a823bcebee5'
     AND v.status = 'approved' AND p.status = 'paid';
  IF v_paid <> 6 THEN
    RAISE EXCEPTION 'pós-check: esperava 6 vendas approved/paid, achei %', v_paid;
  END IF;

  SELECT COALESCE(SUM(CASE WHEN tipo='credit' THEN valor ELSE -valor END), 0)
    INTO v_saldo FROM creditos
   WHERE cliente_id = 'f14870f7-236f-4fb2-a64c-a9baa3c97775' AND status = 'confirmed';
  IF v_saldo <> 213.0 THEN
    RAISE EXCEPTION 'pós-check: saldo da Lara deveria voltar a 213, está %', v_saldo;
  END IF;

  SELECT total_qty, participants_count INTO v_qty, v_parts FROM pacotes
   WHERE id = '3abca42f-2c5e-4859-9595-3a823bcebee5';
  IF v_qty <> 24 OR v_parts <> 6 THEN
    RAISE EXCEPTION 'pós-check: totais do pacote = %/%', v_qty, v_parts;
  END IF;
END $$;

COMMIT;
