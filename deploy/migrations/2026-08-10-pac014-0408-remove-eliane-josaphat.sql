-- PAC014/0408 — retirar ELIANE SOUZA e Josaphat Soares do pacote (com crédito),
-- manter as 7 restantes e devolver o pacote pro estado "separado".
--
-- Contexto: o pacote foi cancelado em 06/08 14:56 (cascade gerou 9 créditos de
-- R$170) e restaurado minutos depois. O restore não descancela vendas nem
-- estorna crédito, então o pacote foi enviado em 07/08 com as 9 vendas ainda
-- 'cancelled'. Escopo aqui: só o que pertence a este pacote.
--
-- Fora de escopo (decisão do dia 10/08): o crédito da Renata (R$170 deste
-- pacote, nunca estornado) foi consumido em PAC002/0708 e PAC004/0708 —
-- estorná-lo mexeria em outros pacotes.

BEGIN;

-- ---------------------------------------------------------------- pré-checks
DO $$
DECLARE
  v_status text;
  v_pcs int;
  v_pags int;
  v_debito numeric;
BEGIN
  SELECT status INTO v_status FROM pacotes
   WHERE id = 'd9180d54-1659-474c-b2fb-43cc71a2487f'
     AND friendly_id = 'PAC014/0408';
  IF v_status IS DISTINCT FROM 'approved' THEN
    RAISE EXCEPTION 'pacote ausente ou status inesperado: %', v_status;
  END IF;

  SELECT count(*) INTO v_pcs FROM pacote_clientes
   WHERE pacote_id = 'd9180d54-1659-474c-b2fb-43cc71a2487f';
  IF v_pcs <> 9 THEN
    RAISE EXCEPTION 'esperava 9 pacote_clientes, achei %', v_pcs;
  END IF;

  -- as duas que saem não podem ter pagamento (FK travaria o DELETE da venda)
  SELECT count(*) INTO v_pags FROM pagamentos
   WHERE venda_id IN ('94487108-6a2f-4b0a-ac99-55d2d11b2390',
                      'd6a9aeb4-a289-4a7f-93f6-90cc8b7d7bb6');
  IF v_pags <> 0 THEN
    RAISE EXCEPTION 'vendas a remover têm % pagamento(s) — abortando', v_pags;
  END IF;

  SELECT valor INTO v_debito FROM creditos
   WHERE id = 'fdf86659-ce16-42b1-b433-81b1d3b39cb3';
  IF v_debito IS DISTINCT FROM 170.0 THEN
    RAISE EXCEPTION 'débito de estorno da ELIANE não confere: %', v_debito;
  END IF;
END $$;

-- 1) Soltar o ponteiro dos créditos pras vendas que serão apagadas.
--    Não altera valor nem saldo — só destrava creditos_venda_id_fkey.
UPDATE creditos SET venda_id = NULL
 WHERE venda_id IN ('94487108-6a2f-4b0a-ac99-55d2d11b2390',
                    'd6a9aeb4-a289-4a7f-93f6-90cc8b7d7bb6');

-- 2) Devolver o crédito da ELIANE: apaga o estorno manual de 06/08 15:04.
--    Josaphat já está com o crédito dele (lançado e gasto) — nada a fazer.
DELETE FROM creditos WHERE id = 'fdf86659-ce16-42b1-b433-81b1d3b39cb3';

-- 3) Tirar as duas do pacote (pagamentos já não existem).
DELETE FROM vendas
 WHERE id IN ('94487108-6a2f-4b0a-ac99-55d2d11b2390',
              'd6a9aeb4-a289-4a7f-93f6-90cc8b7d7bb6');

DELETE FROM pacote_clientes
 WHERE id IN ('2f80033b-39a7-4f6f-9df5-4c5c67cc4698',
              '2c560f30-b99c-4234-8daf-a8832c7ec48c');

-- 4) Sanear as 7 que ficam: o restore nunca descancelou as vendas, o que fazia
--    o portal exibir "Cancelado — Em falta no fornecedor" num pedido entregue.
UPDATE vendas SET status = 'approved', updated_at = now()
 WHERE pacote_id = 'd9180d54-1659-474c-b2fb-43cc71a2487f'
   AND status = 'cancelled';

-- 5) Totais + limpar rastro do cancelamento + enviado -> separado.
UPDATE pacotes SET
    total_qty          = 35,
    participants_count = 7,
    capacidade_total   = 35,
    cancel_reason      = NULL,
    shipped_at         = NULL,
    shipped_by         = NULL,
    updated_at         = now()
 WHERE id = 'd9180d54-1659-474c-b2fb-43cc71a2487f';

UPDATE pacote_clientes SET shipped_at = NULL, updated_at = now()
 WHERE pacote_id = 'd9180d54-1659-474c-b2fb-43cc71a2487f';

-- --------------------------------------------------------------- pós-checks
DO $$
DECLARE
  v_pcs int; v_vendas int; v_cancel int; v_pags_paid int; v_saldo numeric;
BEGIN
  SELECT count(*) INTO v_pcs FROM pacote_clientes
   WHERE pacote_id = 'd9180d54-1659-474c-b2fb-43cc71a2487f';
  SELECT count(*), count(*) FILTER (WHERE status = 'cancelled')
    INTO v_vendas, v_cancel FROM vendas
   WHERE pacote_id = 'd9180d54-1659-474c-b2fb-43cc71a2487f';
  SELECT count(*) INTO v_pags_paid FROM pagamentos p
    JOIN vendas v ON v.id = p.venda_id
   WHERE v.pacote_id = 'd9180d54-1659-474c-b2fb-43cc71a2487f'
     AND p.status = 'paid';
  SELECT COALESCE(SUM(CASE WHEN tipo='credit' THEN valor ELSE -valor END), 0)
    INTO v_saldo FROM creditos
   WHERE cliente_id = '6dbf1236-6353-44b5-826b-14906ee8ba51'  -- ELIANE
     AND status = 'confirmed';

  IF v_pcs <> 7 OR v_vendas <> 7 OR v_cancel <> 0 OR v_pags_paid <> 7 THEN
    RAISE EXCEPTION 'pós-check falhou: pcs=% vendas=% canceladas=% pagas=%',
      v_pcs, v_vendas, v_cancel, v_pags_paid;
  END IF;
  IF v_saldo <> 170.0 THEN
    RAISE EXCEPTION 'saldo da ELIANE deveria ser 170, está %', v_saldo;
  END IF;
END $$;

COMMIT;
