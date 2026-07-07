-- Limpeza pré-deploy do modelo de reserva de crédito (2026-07-07).
-- Roda ANTES de subir o código que faz pending abater saldo.
-- Executar no raylook_raylook-postgres (db raylook, user raylook_owner).
-- Revisar a saída do pré-check; só dar COMMIT se zerar. Senão, ROLLBACK.

BEGIN;

-- (1) Apagar as 8 reservas pending órfãs. Auditoria (spec §5.0) confirmou:
--     todos os pedidos cobertos já estão paid/cancelled; cada cliente já tem
--     débito confirmado = crédito. Apagar não coleta nada a menos e devolve
--     o saldo a >= 0.
DELETE FROM creditos
WHERE tipo = 'debit' AND status = 'pending';

-- (2) MILENA (final 6005): remover o débito manual duplicado 'PAGOU DIRETO PELO MP'.
--     O crédito de 138 já foi consumido pelo débito 'Crédito aplicado' da ordem
--     de R$204 (paga). Saldo -138 -> 0.
DELETE FROM creditos
WHERE tipo = 'debit' AND status = 'confirmed'
  AND descricao = 'PAGOU DIRETO PELO MP'
  AND cliente_id = (
    SELECT id FROM clientes
    WHERE regexp_replace(celular, '\D', '', 'g') LIKE '%6005'
  );

-- PRÉ-CHECK (visual): deve retornar 0 linhas (nenhum saldo negativo, nenhuma reserva pending).
SELECT cliente_id,
       SUM(CASE WHEN tipo='credit' THEN valor ELSE -valor END)
         FILTER (WHERE status='confirmed') AS saldo,
       COUNT(*) FILTER (WHERE status='pending') AS pend
FROM creditos
GROUP BY cliente_id
HAVING SUM(CASE WHEN tipo='credit' THEN valor ELSE -valor END)
         FILTER (WHERE status='confirmed') < 0
    OR COUNT(*) FILTER (WHERE status='pending') > 0;

-- GUARD: aborta a transação (auto-ROLLBACK) se sobrar saldo negativo ou reserva
-- pending. Torna o COMMIT abaixo seguro mesmo se rodado via `psql -f`: só efetiva
-- estado limpo; qualquer anomalia estoura exceção e desfaz tudo.
DO $$
DECLARE bad int;
BEGIN
  SELECT count(*) INTO bad FROM (
    SELECT cliente_id FROM creditos GROUP BY cliente_id
    HAVING SUM(CASE WHEN tipo='credit' THEN valor ELSE -valor END)
             FILTER (WHERE status='confirmed') < 0
        OR COUNT(*) FILTER (WHERE status='pending') > 0
  ) q;
  IF bad > 0 THEN
    RAISE EXCEPTION 'pre-check falhou: % cliente(s) com saldo<0 ou pending remanescente — abortando', bad;
  END IF;
END $$;

COMMIT;
