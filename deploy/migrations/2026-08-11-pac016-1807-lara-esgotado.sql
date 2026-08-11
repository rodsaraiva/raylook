-- PAC016/1807 — cancelar o pedido da Lara (553498152264) por ESGOTADO,
-- devolver os R$120 que ela pagou como crédito e fechar o envio do pacote.
--
-- Contexto: o pacote fechou 18/07 com 24 peças / 6 clientes e todos pagaram.
-- Cinco receberam (último envio 03/08 12:23, La'Lola). A Lara pagou em 18/07
-- mas nunca teve `shipped_at` — o QR da etiqueta dela não foi lido —, então o
-- pacote está travado em "separado" desde 23/07 por causa de um único cliente
-- (_derive_state só vira 'enviado' quando TODOS os pacote_clientes têm
-- shipped_at). A admin pediu pra remover/cancelar o pedido dela.
--
-- Por que não usar o botão "Remover" do modal: o endpoint
-- DELETE /packages/{id}/clients/{cliente_id} apaga pagamento+venda em hard
-- delete, sem gerar crédito — os R$120 dela sumiriam do sistema e o pedido
-- desapareceria do portal. Aqui espelhamos o que package_cancellation_service
-- faz por cliente pago (crédito 100% + venda/pagamento 'cancelled'), e só o
-- pacote_clientes é apagado, pra que o pacote passe a somar 5/5 enviados.
--
-- Efeitos:
--   creditos            -> +R$120 confirmed (saldo da Lara: 213 -> 333)
--   vendas/pagamentos   -> 'cancelled' (rastro contábil preservado)
--   pacote_clientes     -> linha da Lara apagada (venda.pacote_cliente_id
--                          vira NULL pela FK ON DELETE SET NULL)
--   votos               -> 'out': a enquete segue aberta e sem isso ela voltaria
--                          ao pool e seria cobrada de novo pelo mesmo BODY
--   pacotes             -> 20 peças / 5 clientes, cancel_reason ESGOTADO,
--                          shipped_at = data real da última remessa (03/08)
--
-- Rollback: 2026-08-11-pac016-1807-lara-esgotado-rollback.sql

BEGIN;

-- ---------------------------------------------------------------- pré-checks
DO $$
DECLARE
  v_pkg_status  text;
  v_pcs         int;
  v_shipped     int;
  v_venda       text;
  v_pag         text;
  v_total       numeric;
  v_credito     int;
  v_saldo       numeric;
BEGIN
  SELECT status INTO v_pkg_status FROM pacotes
   WHERE id = '3abca42f-2c5e-4859-9595-3a823bcebee5'
     AND friendly_id = 'PAC016/1807';
  IF v_pkg_status IS DISTINCT FROM 'approved' THEN
    RAISE EXCEPTION 'pacote ausente ou status inesperado: %', v_pkg_status;
  END IF;

  -- 6 clientes, exatamente 5 enviados (a Lara é a única que falta)
  SELECT count(*), count(*) FILTER (WHERE shipped_at IS NOT NULL)
    INTO v_pcs, v_shipped FROM pacote_clientes
   WHERE pacote_id = '3abca42f-2c5e-4859-9595-3a823bcebee5';
  IF v_pcs <> 6 OR v_shipped <> 5 THEN
    RAISE EXCEPTION 'esperava 6 clientes com 5 enviados, achei %/% ', v_shipped, v_pcs;
  END IF;

  -- e a que falta tem de ser exatamente a linha da Lara
  PERFORM 1 FROM pacote_clientes
   WHERE id = '05a31c2b-edb2-4650-9f15-406f1144cd81'
     AND cliente_id = 'f14870f7-236f-4fb2-a64c-a9baa3c97775'
     AND pacote_id = '3abca42f-2c5e-4859-9595-3a823bcebee5'
     AND shipped_at IS NULL AND qty = 4;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'pacote_cliente da Lara não confere (id/qty/shipped_at)';
  END IF;

  -- venda dela: approved e ainda apontando pro pacote_cliente
  SELECT status, total_amount INTO v_venda, v_total FROM vendas
   WHERE id = '133831ce-cd43-4839-9f2b-1f006675f4a0'
     AND pacote_cliente_id = '05a31c2b-edb2-4650-9f15-406f1144cd81';
  IF v_venda IS DISTINCT FROM 'approved' OR v_total IS DISTINCT FROM 120.0 THEN
    RAISE EXCEPTION 'venda da Lara inesperada: status=% total=%', v_venda, v_total;
  END IF;

  -- pagamento tem de estar PAGO — é o que justifica o crédito
  SELECT status INTO v_pag FROM pagamentos
   WHERE id = '925a628a-df0c-4b66-badc-82bc293384a1'
     AND venda_id = '133831ce-cd43-4839-9f2b-1f006675f4a0';
  IF v_pag IS DISTINCT FROM 'paid' THEN
    RAISE EXCEPTION 'pagamento da Lara não está pago (%) — crédito não se justifica', v_pag;
  END IF;

  -- idempotência: não lançar o crédito duas vezes
  SELECT count(*) INTO v_credito FROM creditos
   WHERE venda_id = '133831ce-cd43-4839-9f2b-1f006675f4a0' AND tipo = 'credit';
  IF v_credito <> 0 THEN
    RAISE EXCEPTION 'já existe crédito pra esta venda (%) — script já rodou?', v_credito;
  END IF;

  SELECT COALESCE(SUM(CASE WHEN tipo='credit' THEN valor ELSE -valor END), 0)
    INTO v_saldo FROM creditos
   WHERE cliente_id = 'f14870f7-236f-4fb2-a64c-a9baa3c97775' AND status = 'confirmed';
  IF v_saldo <> 213.0 THEN
    RAISE EXCEPTION 'saldo da Lara mudou desde a análise: % (esperado 213)', v_saldo;
  END IF;
END $$;

-- 1) Crédito de R$120 — mesmo formato do cascade de cancelamento.
--    id fixo pro rollback conseguir apagar exatamente esta linha.
INSERT INTO creditos (id, cliente_id, tipo, status, valor, pacote_id, venda_id,
                      descricao, created_by, created_at)
VALUES ('3392f2c0-95b8-4e6f-b7bd-ce4487165a83',
        'f14870f7-236f-4fb2-a64c-a9baa3c97775',
        'credit', 'confirmed', 120.0,
        '3abca42f-2c5e-4859-9595-3a823bcebee5',
        '133831ce-cd43-4839-9f2b-1f006675f4a0',
        'Cancelamento pacote #PAC016/1807', 'admin', now());

-- 2) Venda e pagamento cancelados. Ficam no banco de propósito: é o que faz o
--    pedido aparecer no portal dela com a tag "Cancelado" + motivo, em vez de
--    sumir (get_client_orders descarta venda sem pagamento).
UPDATE vendas SET status = 'cancelled', updated_at = now()
 WHERE id = '133831ce-cd43-4839-9f2b-1f006675f4a0';

UPDATE pagamentos SET status = 'cancelled', updated_at = now()
 WHERE id = '925a628a-df0c-4b66-badc-82bc293384a1';

-- 3) Tira do pacote. É o que faz o pacote somar 5/5 enviados e destravar.
DELETE FROM pacote_clientes WHERE id = '05a31c2b-edb2-4650-9f15-406f1144cd81';

-- 4) Voto pra 'out'. A enquete 63c0caa6 segue 'open'; sem isso o
--    _accumulate_pending deixaria de descontar a qty dela (o pacote_cliente
--    sumiu) e o próximo voto na enquete a puxaria pra um pacote novo do mesmo
--    BODY que acabou de ser cancelado por falta de estoque.
UPDATE votos SET status = 'out', updated_at = now()
 WHERE id = '07bf5ffb-1c1c-428d-9ac6-1e3f938aa692';

-- 5) Pacote: totais sem a Lara, motivo pro portal e fecha o envio com a data
--    real da última remessa (La'Lola, 03/08 12:23) em vez de now().
UPDATE pacotes SET
    total_qty          = 20,
    participants_count = 5,
    capacidade_total   = 20,
    cancel_reason      = 'ESGOTADO',
    shipped_at         = '2026-08-03 12:23:24.714343-03'::timestamptz,
    shipped_by         = 'admin',
    updated_at         = now()
 WHERE id = '3abca42f-2c5e-4859-9595-3a823bcebee5';

-- --------------------------------------------------------------- pós-checks
DO $$
DECLARE
  v_pcs int; v_shipped int; v_paid int;
  v_venda text; v_pag text; v_voto text;
  v_saldo numeric; v_pending numeric;
  v_qty int; v_parts int;
BEGIN
  SELECT count(*), count(*) FILTER (WHERE shipped_at IS NOT NULL)
    INTO v_pcs, v_shipped FROM pacote_clientes
   WHERE pacote_id = '3abca42f-2c5e-4859-9595-3a823bcebee5';
  IF v_pcs <> 5 OR v_shipped <> 5 THEN
    RAISE EXCEPTION 'pós-check: esperava 5/5 enviados, achei %/%', v_shipped, v_pcs;
  END IF;

  -- as 5 vendas que ficam continuam pagas e intocadas
  SELECT count(*) INTO v_paid FROM pagamentos p
    JOIN vendas v ON v.id = p.venda_id
   WHERE v.pacote_id = '3abca42f-2c5e-4859-9595-3a823bcebee5'
     AND v.status = 'approved' AND p.status = 'paid';
  IF v_paid <> 5 THEN
    RAISE EXCEPTION 'pós-check: esperava 5 vendas approved/paid, achei %', v_paid;
  END IF;

  SELECT status INTO v_venda FROM vendas WHERE id = '133831ce-cd43-4839-9f2b-1f006675f4a0';
  SELECT status INTO v_pag   FROM pagamentos WHERE id = '925a628a-df0c-4b66-badc-82bc293384a1';
  SELECT status INTO v_voto  FROM votos WHERE id = '07bf5ffb-1c1c-428d-9ac6-1e3f938aa692';
  IF v_venda <> 'cancelled' OR v_pag <> 'cancelled' OR v_voto <> 'out' THEN
    RAISE EXCEPTION 'pós-check: venda=% pagamento=% voto=%', v_venda, v_pag, v_voto;
  END IF;

  SELECT COALESCE(SUM(CASE WHEN tipo='credit' THEN valor ELSE -valor END), 0)
    INTO v_saldo FROM creditos
   WHERE cliente_id = 'f14870f7-236f-4fb2-a64c-a9baa3c97775' AND status = 'confirmed';
  SELECT COALESCE(SUM(valor), 0) INTO v_pending FROM creditos
   WHERE cliente_id = 'f14870f7-236f-4fb2-a64c-a9baa3c97775' AND status = 'pending';
  IF v_saldo <> 333.0 THEN
    RAISE EXCEPTION 'pós-check: saldo da Lara deveria ser 333, está %', v_saldo;
  END IF;
  IF v_pending <> 0 THEN
    RAISE EXCEPTION 'pós-check: sobrou % em reserva pending', v_pending;
  END IF;

  SELECT total_qty, participants_count INTO v_qty, v_parts FROM pacotes
   WHERE id = '3abca42f-2c5e-4859-9595-3a823bcebee5';
  IF v_qty <> 20 OR v_parts <> 5 THEN
    RAISE EXCEPTION 'pós-check: totais do pacote = %/%', v_qty, v_parts;
  END IF;
END $$;

COMMIT;
