-- PRD-011 fatia 3: prazo de faturamento do owner.
-- Aditiva e idempotente. owner.criado_em já existe e não é recriado.
--
--   psql "$DATABASE_URL" -f migrations/owner_cobranca_faturamento.sql

ALTER TABLE owner_configuracao_cobranca
ADD COLUMN IF NOT EXISTS dias_faturamento INTEGER NULL;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'ck_owner_config_cobranca_dias_faturamento'
  ) THEN
    ALTER TABLE owner_configuracao_cobranca
      ADD CONSTRAINT ck_owner_config_cobranca_dias_faturamento
      CHECK (dias_faturamento IS NULL OR (dias_faturamento >= 0 AND dias_faturamento <= 365));
  END IF;
END $$;

ALTER TABLE owner_fechamento
ADD COLUMN IF NOT EXISTS data_faturamento DATE NULL;
