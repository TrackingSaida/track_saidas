-- Onboarding do seller: guarda o frontend que iniciou o OAuth.
-- O callback de produção usa esse endereço para devolver o seller ao wizard.
-- Aditiva e idempotente. Executar antes do deploy do callback de retorno.

ALTER TABLE seller_convite_uso ADD COLUMN IF NOT EXISTS retorno_origem TEXT;
