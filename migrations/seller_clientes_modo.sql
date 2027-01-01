-- Sellers por configuração: modo de clientes e cadastro mínimo.
-- Aditiva e idempotente. Não edita migrations anteriores.

ALTER TABLE owner
    ADD COLUMN IF NOT EXISTS clientes_modo TEXT NULL;

UPDATE owner
SET clientes_modo = CASE
    WHEN lower(coalesce(tipo_owner, 'subbase')) = 'base' THEN 'sellers'
    ELSE 'bases'
END
WHERE clientes_modo IS NULL OR btrim(clientes_modo) = '';

ALTER TABLE owner
    ALTER COLUMN clientes_modo SET DEFAULT 'bases';

UPDATE owner
SET clientes_modo = 'bases'
WHERE clientes_modo IS NULL;

ALTER TABLE owner
    ALTER COLUMN clientes_modo SET NOT NULL;

COMMENT ON COLUMN owner.clientes_modo IS 'bases | sellers | ambos. Owner tipo base fica travado em sellers.';

ALTER TABLE base_seller_dados ALTER COLUMN cnpj DROP NOT NULL;
ALTER TABLE base_seller_dados ALTER COLUMN rua DROP NOT NULL;
ALTER TABLE base_seller_dados ALTER COLUMN numero DROP NOT NULL;
ALTER TABLE base_seller_dados ALTER COLUMN bairro DROP NOT NULL;
ALTER TABLE base_seller_dados ALTER COLUMN cidade DROP NOT NULL;
ALTER TABLE base_seller_dados ALTER COLUMN cep DROP NOT NULL;

ALTER TABLE seller_convite_uso
    ADD COLUMN IF NOT EXISTS cobertura_confirmada_em TIMESTAMP NULL;

ALTER TABLE base ALTER COLUMN base DROP NOT NULL;

DO $$
DECLARE r record;
BEGIN
  FOR r IN
    SELECT c.conname
    FROM pg_constraint c
    JOIN pg_class t ON t.oid = c.conrelid
    WHERE t.relname = 'shopee_tokens'
      AND c.contype = 'u'
      AND pg_get_constraintdef(c.oid) ILIKE '%shop_id%'
      AND pg_get_constraintdef(c.oid) NOT ILIKE '%sub_base%'
  LOOP
    EXECUTE format('ALTER TABLE shopee_tokens DROP CONSTRAINT IF EXISTS %I', r.conname);
  END LOOP;
END $$;

DO $$
DECLARE r record;
BEGIN
  FOR r IN
    SELECT i.relname AS indexname
    FROM pg_index x
    JOIN pg_class t ON t.oid = x.indrelid
    JOIN pg_class i ON i.oid = x.indexrelid
    WHERE t.relname = 'shopee_tokens'
      AND x.indisunique
      AND pg_get_indexdef(x.indexrelid) ILIKE '%shop_id%'
      AND pg_get_indexdef(x.indexrelid) NOT ILIKE '%sub_base%'
  LOOP
    EXECUTE format('DROP INDEX IF EXISTS %I', r.indexname);
  END LOOP;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS uq_shopee_tokens_shop_sub_base
    ON shopee_tokens (shop_id, sub_base);
