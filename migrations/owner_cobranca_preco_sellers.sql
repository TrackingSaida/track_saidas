-- PRD-011 fatia 2: segundo preço (sellers) e snapshot dual no fechamento.
-- Aditiva e idempotente. Fechamento antigo permanece com um preço (campos nulos).
--
--   psql "$DATABASE_URL" -f migrations/owner_cobranca_preco_sellers.sql

BEGIN;

ALTER TABLE owner_preco_vigencia
ADD COLUMN IF NOT EXISTS escopo TEXT NOT NULL DEFAULT 'bases';

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'ck_owner_preco_vigencia_escopo'
  ) THEN
    ALTER TABLE owner_preco_vigencia
      ADD CONSTRAINT ck_owner_preco_vigencia_escopo CHECK (escopo IN ('bases', 'sellers'));
  END IF;
END $$;

ALTER TABLE owner_preco_vigencia
DROP CONSTRAINT IF EXISTS uq_owner_preco_vigencia_inicio;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'uq_owner_preco_vigencia_escopo_inicio'
  ) THEN
    ALTER TABLE owner_preco_vigencia
      ADD CONSTRAINT uq_owner_preco_vigencia_escopo_inicio UNIQUE (owner_id, escopo, inicio);
  END IF;
END $$;

ALTER TABLE owner_fechamento ADD COLUMN IF NOT EXISTS qtd_sellers INTEGER NULL;
ALTER TABLE owner_fechamento ADD COLUMN IF NOT EXISTS preco_sellers NUMERIC(12, 4) NULL;
ALTER TABLE owner_fechamento ADD COLUMN IF NOT EXISTS valor_sellers NUMERIC(14, 2) NULL;
ALTER TABLE owner_fechamento ADD COLUMN IF NOT EXISTS qtd_bases INTEGER NULL;
ALTER TABLE owner_fechamento ADD COLUMN IF NOT EXISTS preco_bases NUMERIC(12, 4) NULL;
ALTER TABLE owner_fechamento ADD COLUMN IF NOT EXISTS valor_bases NUMERIC(14, 2) NULL;

-- Preço aplicado em cada unidade. Fechamento antigo permanece com as colunas nulas.
ALTER TABLE owner_fechamento_item ADD COLUMN IF NOT EXISTS escopo_preco TEXT NULL;
ALTER TABLE owner_fechamento_item ADD COLUMN IF NOT EXISTS preco_unitario NUMERIC(12, 4) NULL;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'ck_owner_fechamento_item_escopo_preco'
  ) THEN
    ALTER TABLE owner_fechamento_item
      ADD CONSTRAINT ck_owner_fechamento_item_escopo_preco
      CHECK (escopo_preco IS NULL OR escopo_preco IN ('bases', 'sellers'));
  END IF;
END $$;

COMMIT;
