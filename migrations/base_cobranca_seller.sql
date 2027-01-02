-- PRD-011 fatia 1: sinal seller/base no cliente para a cobrança do owner.
-- Aditiva e idempotente. Isolamento por sub_base no backfill.
--
--   psql "$DATABASE_URL" -f migrations/base_cobranca_seller.sql

ALTER TABLE base
ADD COLUMN IF NOT EXISTS cobranca_seller BOOLEAN NOT NULL DEFAULT false;

COMMENT ON COLUMN base.cobranca_seller IS
  'Marca persistente de seller para cobrança. Autenticação e convite preenchem; o admin pode corrigir no modo Ambos.';

-- Owner só sellers: todos os clientes da sub_base, salvo base que entrega.
UPDATE base b
SET cobranca_seller = true
FROM owner o
WHERE o.sub_base = b.sub_base
  AND lower(coalesce(o.clientes_modo, 'bases')) = 'sellers'
  AND coalesce(b.entrega_pedidos, false) = false
  AND b.cobranca_seller = false;

-- Autenticação ML já existente, em qualquer modo, salvo base que entrega.
UPDATE base b
SET cobranca_seller = true
WHERE coalesce(b.entrega_pedidos, false) = false
  AND b.cobranca_seller = false
  AND EXISTS (
    SELECT 1
    FROM ml_conexoes c
    WHERE c.id_base = b.id_base
      AND c.sub_base = b.sub_base
  );

-- Autenticação Shopee já existente.
UPDATE base b
SET cobranca_seller = true
WHERE coalesce(b.entrega_pedidos, false) = false
  AND b.cobranca_seller = false
  AND EXISTS (
    SELECT 1
    FROM shopee_tokens t
    WHERE t.id_base = b.id_base
      AND t.sub_base = b.sub_base
  );

-- Convite/onboarding já vinculado, no modo Ambos.
UPDATE base b
SET cobranca_seller = true
FROM owner o
WHERE o.sub_base = b.sub_base
  AND lower(coalesce(o.clientes_modo, 'bases')) = 'ambos'
  AND coalesce(b.entrega_pedidos, false) = false
  AND b.cobranca_seller = false
  AND EXISTS (
    SELECT 1
    FROM seller_convite_uso u
    WHERE u.id_base = b.id_base
      AND u.sub_base = b.sub_base
  );

-- Base que entrega permanece base.
UPDATE base
SET cobranca_seller = false
WHERE coalesce(entrega_pedidos, false) = true
  AND cobranca_seller = true;
