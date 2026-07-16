-- F-066: relaxa os CHECK de qty para as sessões de acúmulo (Bernardo)
-- aceitarem qualquer quantidade.
--
-- Contexto: enquetes gerais fecham por subset-sum 24 e só usam quantidades em
-- ALLOWED_QTY {3,4,6,8,9,12,16,20,24}. A sessão Bernardo (modo acúmulo) aceita
-- qualquer opção com qty > 0, mas os CHECK de banco (qty IN (...)) rejeitavam o
-- INSERT dessas opções/votos. A restrição das enquetes gerais passou a ser
-- garantida na camada de aplicação — `whatsapp_domain_service`:
-- `PollService.upsert_poll` e `VoteService.process_vote` são session-aware e só
-- filtram ALLOWED_QTY nas gerais. O banco fica com a sanidade básica do valor.
--
-- Novos limites:
--   enquete_alternativas.qty  > 0   (opção precisa ter quantidade positiva)
--   votos.qty                 >= 0  (0 = voto removido / status 'out')
--   votos_eventos.qty         >= 0  (0 = evento de remoção)
--
-- Idempotente (DROP ... IF EXISTS antes de recriar). Todos os valores atuais são
-- subconjunto dos novos limites, então o ADD CONSTRAINT valida sem rejeitar
-- nenhuma linha existente. Reversibilidade: só é seguro repor os CHECK antigos
-- ENQUANTO não existir qty fora de ALLOWED_QTY gravada; depois que a primeira
-- alternativa/voto Bernardo com qty livre (ex.: 5) entrar, o rollback exige antes
-- limpar/migrar essas linhas, senão o ADD CONSTRAINT antigo falha.
--
-- Pré-check dos nomes/defs atuais (rodar antes, informativo):
--   SELECT conrelid::regclass, conname, pg_get_constraintdef(oid)
--     FROM pg_constraint
--    WHERE conname IN ('enquete_alternativas_qty_check','votos_qty_check','votos_eventos_qty_check');

BEGIN;

ALTER TABLE enquete_alternativas DROP CONSTRAINT IF EXISTS enquete_alternativas_qty_check;
ALTER TABLE enquete_alternativas ADD CONSTRAINT enquete_alternativas_qty_check CHECK (qty > 0);

ALTER TABLE votos DROP CONSTRAINT IF EXISTS votos_qty_check;
ALTER TABLE votos ADD CONSTRAINT votos_qty_check CHECK (qty >= 0);

ALTER TABLE votos_eventos DROP CONSTRAINT IF EXISTS votos_eventos_qty_check;
ALTER TABLE votos_eventos ADD CONSTRAINT votos_eventos_qty_check CHECK (qty >= 0);

COMMIT;
