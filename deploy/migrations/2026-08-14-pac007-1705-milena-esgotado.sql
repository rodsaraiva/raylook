-- PAC007/1705 — cancelar o pedido da MILENA ALMEIDA (557391166005) por ESGOTADO
-- e devolver os R$138 que ela pagou como crédito.
--
-- Mesmo procedimento do 2026-08-11-pac016-1807-lara-esgotado.sql: espelha o que
-- package_cancellation_service faz por cliente pago (crédito 100% + venda e
-- pagamento 'cancelled'), apaga só o pacote_clientes e joga o voto pra 'out'.
-- Não usar o botão "Remover" do modal: ele apaga venda+pagamento em hard delete
-- sem gerar crédito, e o pedido sumiria do portal dela em vez de aparecer como
-- cancelado.
--
-- DIFERENÇA IMPORTANTE em relação ao PAC016/1807: lá a saída da cliente fechava
-- o pacote em 5/5 e ele virava 'enviado'. Aqui NÃO — das 4 clientes só a ELIANE
-- foi enviada; Leka Store e Joelma Sousa Oliveira seguem sem shipped_at. Então:
--   * pacotes.shipped_at continua NULL de propósito (o pacote não foi enviado);
--   * com um pagamento 'cancelled' no meio, _derive_state perde o all_paid e o
--     pacote sai de "separado" para "confirmado" até as outras duas saírem.
--     É regressão conhecida da derivação, não erro deste script.
--
-- Efeitos:
--   creditos        -> +R$138 confirmed (saldo da MILENA: 0 -> 138)
--   vendas/pagtos   -> 'cancelled' (rastro contábil preservado)
--   pacote_clientes -> linha dela apagada (venda.pacote_cliente_id vira NULL
--                      pela FK ON DELETE SET NULL)
--   votos           -> 'out': a enquete 68562648 segue aberta e sem isso ela
--                      voltaria ao pool e seria cobrada de novo pela mesma MEIA
--   pacotes         -> 18 peças / 3 clientes, cancel_reason ESGOTADO
--
-- Rollback: 2026-08-14-pac007-1705-milena-esgotado-rollback.sql

BEGIN;

-- ---------------------------------------------------------------- pré-checks
DO $$
DECLARE
  v_pkg_status text;
  v_pcs        int;
  v_shipped    int;
  v_venda      text;
  v_total      numeric;
  v_pag        text;
  v_credito    int;
  v_saldo      numeric;
BEGIN
  SELECT status INTO v_pkg_status FROM pacotes
   WHERE id = 'd1a4e0d8-627d-4c5e-85cf-2c3f1988e3ea'
     AND friendly_id = 'PAC007/1705';
  IF v_pkg_status IS DISTINCT FROM 'approved' THEN
    RAISE EXCEPTION 'pacote ausente ou status inesperado: %', v_pkg_status;
  END IF;

  -- 4 clientes, só 1 enviada (ELIANE). Se esse número mudou, alguém despachou
  -- as outras no meio tempo e a conta de totais abaixo não vale mais.
  SELECT count(*), count(*) FILTER (WHERE shipped_at IS NOT NULL)
    INTO v_pcs, v_shipped FROM pacote_clientes
   WHERE pacote_id = 'd1a4e0d8-627d-4c5e-85cf-2c3f1988e3ea';
  IF v_pcs <> 4 OR v_shipped <> 1 THEN
    RAISE EXCEPTION 'esperava 4 clientes com 1 enviada, achei %/%', v_shipped, v_pcs;
  END IF;

  PERFORM 1 FROM pacote_clientes
   WHERE id = '7c3f4d46-0624-42b8-b975-79639745e135'
     AND cliente_id = '27c44a0c-99c7-4c7f-9c27-c892228e66a3'
     AND pacote_id = 'd1a4e0d8-627d-4c5e-85cf-2c3f1988e3ea'
     AND shipped_at IS NULL AND qty = 6;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'pacote_cliente da MILENA não confere (id/qty/shipped_at)';
  END IF;

  SELECT status, total_amount INTO v_venda, v_total FROM vendas
   WHERE id = '6d1ab292-7ec1-41f8-9975-548f0bd02028'
     AND pacote_cliente_id = '7c3f4d46-0624-42b8-b975-79639745e135';
  IF v_venda IS DISTINCT FROM 'approved' OR v_total IS DISTINCT FROM 138.0 THEN
    RAISE EXCEPTION 'venda da MILENA inesperada: status=% total=%', v_venda, v_total;
  END IF;

  -- pagamento tem de estar PAGO — é o que justifica o crédito
  SELECT status INTO v_pag FROM pagamentos
   WHERE id = 'ac530026-fdb5-4435-8ee4-494da60d7908'
     AND venda_id = '6d1ab292-7ec1-41f8-9975-548f0bd02028';
  IF v_pag IS DISTINCT FROM 'paid' THEN
    RAISE EXCEPTION 'pagamento da MILENA não está pago (%) — crédito não se justifica', v_pag;
  END IF;

  -- idempotência: não lançar o crédito duas vezes
  SELECT count(*) INTO v_credito FROM creditos
   WHERE venda_id = '6d1ab292-7ec1-41f8-9975-548f0bd02028' AND tipo = 'credit';
  IF v_credito <> 0 THEN
    RAISE EXCEPTION 'já existe crédito pra esta venda (%) — script já rodou?', v_credito;
  END IF;

  SELECT COALESCE(SUM(CASE WHEN tipo='credit' THEN valor ELSE -valor END), 0)
    INTO v_saldo FROM creditos
   WHERE cliente_id = '27c44a0c-99c7-4c7f-9c27-c892228e66a3' AND status = 'confirmed';
  IF v_saldo <> 0.0 THEN
    RAISE EXCEPTION 'saldo da MILENA mudou desde a análise: % (esperado 0)', v_saldo;
  END IF;
END $$;

-- 1) Crédito de R$138 — mesmo formato do cascade de cancelamento.
--    id fixo pro rollback conseguir apagar exatamente esta linha.
INSERT INTO creditos (id, cliente_id, tipo, status, valor, pacote_id, venda_id,
                      descricao, created_by, created_at)
VALUES ('ad06b14d-1182-4b43-af80-e7a066e5b7bd',
        '27c44a0c-99c7-4c7f-9c27-c892228e66a3',
        'credit', 'confirmed', 138.0,
        'd1a4e0d8-627d-4c5e-85cf-2c3f1988e3ea',
        '6d1ab292-7ec1-41f8-9975-548f0bd02028',
        'Cancelamento pacote #PAC007/1705', 'admin', now());

-- 2) Venda e pagamento cancelados. Ficam no banco de propósito: é o que faz o
--    pedido aparecer no portal dela com a tag "Cancelado" + motivo, em vez de
--    sumir (get_client_orders descarta venda sem pagamento).
UPDATE vendas SET status = 'cancelled', updated_at = now()
 WHERE id = '6d1ab292-7ec1-41f8-9975-548f0bd02028';

UPDATE pagamentos SET status = 'cancelled', updated_at = now()
 WHERE id = 'ac530026-fdb5-4435-8ee4-494da60d7908';

-- 3) Tira do pacote.
DELETE FROM pacote_clientes WHERE id = '7c3f4d46-0624-42b8-b975-79639745e135';

-- 4) Voto pra 'out' — enquete 68562648 ainda 'open' com bucket de acúmulo ativo.
UPDATE votos SET status = 'out', updated_at = now()
 WHERE id = 'f2947058-1075-4c41-841f-7a13b8a1f9fa';

-- 5) Pacote: totais sem a MILENA e motivo pro portal.
--    shipped_at NÃO é setado: Leka Store e Joelma continuam sem envio.
UPDATE pacotes SET
    total_qty          = 18,
    participants_count = 3,
    capacidade_total   = 18,
    cancel_reason      = 'ESGOTADO',
    updated_at         = now()
 WHERE id = 'd1a4e0d8-627d-4c5e-85cf-2c3f1988e3ea';

-- --------------------------------------------------------------- pós-checks
DO $$
DECLARE
  v_pcs int; v_shipped int; v_paid int;
  v_venda text; v_pag text; v_voto text;
  v_saldo numeric; v_pending numeric;
  v_qty int; v_parts int; v_ship timestamptz;
BEGIN
  SELECT count(*), count(*) FILTER (WHERE shipped_at IS NOT NULL)
    INTO v_pcs, v_shipped FROM pacote_clientes
   WHERE pacote_id = 'd1a4e0d8-627d-4c5e-85cf-2c3f1988e3ea';
  IF v_pcs <> 3 OR v_shipped <> 1 THEN
    RAISE EXCEPTION 'pós-check: esperava 3 clientes com 1 enviada, achei %/%', v_shipped, v_pcs;
  END IF;

  -- as 3 que ficam continuam pagas e intocadas
  SELECT count(*) INTO v_paid FROM pagamentos p
    JOIN vendas v ON v.id = p.venda_id
   WHERE v.pacote_id = 'd1a4e0d8-627d-4c5e-85cf-2c3f1988e3ea'
     AND v.status = 'approved' AND p.status = 'paid';
  IF v_paid <> 3 THEN
    RAISE EXCEPTION 'pós-check: esperava 3 vendas approved/paid, achei %', v_paid;
  END IF;

  SELECT status INTO v_venda FROM vendas WHERE id = '6d1ab292-7ec1-41f8-9975-548f0bd02028';
  SELECT status INTO v_pag   FROM pagamentos WHERE id = 'ac530026-fdb5-4435-8ee4-494da60d7908';
  SELECT status INTO v_voto  FROM votos WHERE id = 'f2947058-1075-4c41-841f-7a13b8a1f9fa';
  IF v_venda <> 'cancelled' OR v_pag <> 'cancelled' OR v_voto <> 'out' THEN
    RAISE EXCEPTION 'pós-check: venda=% pagamento=% voto=%', v_venda, v_pag, v_voto;
  END IF;

  SELECT COALESCE(SUM(CASE WHEN tipo='credit' THEN valor ELSE -valor END), 0)
    INTO v_saldo FROM creditos
   WHERE cliente_id = '27c44a0c-99c7-4c7f-9c27-c892228e66a3' AND status = 'confirmed';
  SELECT COALESCE(SUM(valor), 0) INTO v_pending FROM creditos
   WHERE cliente_id = '27c44a0c-99c7-4c7f-9c27-c892228e66a3' AND status = 'pending';
  IF v_saldo <> 138.0 THEN
    RAISE EXCEPTION 'pós-check: saldo da MILENA deveria ser 138, está %', v_saldo;
  END IF;
  IF v_pending <> 0 THEN
    RAISE EXCEPTION 'pós-check: sobrou % em reserva pending', v_pending;
  END IF;

  SELECT total_qty, participants_count, shipped_at INTO v_qty, v_parts, v_ship
    FROM pacotes WHERE id = 'd1a4e0d8-627d-4c5e-85cf-2c3f1988e3ea';
  IF v_qty <> 18 OR v_parts <> 3 THEN
    RAISE EXCEPTION 'pós-check: totais do pacote = %/%', v_qty, v_parts;
  END IF;
  IF v_ship IS NOT NULL THEN
    RAISE EXCEPTION 'pós-check: shipped_at não devia ter sido setado (%)', v_ship;
  END IF;
END $$;

COMMIT;
