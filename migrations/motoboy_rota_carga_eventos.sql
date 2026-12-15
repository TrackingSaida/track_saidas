-- Histórico e digest de pedidos que entram/saem da carga em entrega.
-- Aditiva e idempotente. Rodar ANTES do deploy do código que usa a nova unique.

BEGIN;

CREATE TABLE IF NOT EXISTS motoboy_rota_carga_eventos (
    id BIGSERIAL PRIMARY KEY,
    motoboy_id BIGINT NOT NULL REFERENCES motoboys(id_motoboy) ON DELETE CASCADE,
    sub_base TEXT NOT NULL,
    id_saida BIGINT NULL,
    codigo TEXT NULL,
    tipo TEXT NOT NULL,
    sentido TEXT NOT NULL,
    peer_nome TEXT NULL,
    peer_motoboy_id BIGINT NULL REFERENCES motoboys(id_motoboy) ON DELETE SET NULL,
    ator_user_id BIGINT NULL REFERENCES users(id) ON DELETE SET NULL,
    ator_nome TEXT NULL,
    criado_em TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),
    CONSTRAINT ck_rota_carga_sentido CHECK (sentido IN ('entrou', 'saiu'))
);

CREATE INDEX IF NOT EXISTS ix_rota_carga_motoboy_dia
    ON motoboy_rota_carga_eventos (motoboy_id, sub_base, criado_em DESC);

ALTER TABLE push_digest
    ADD COLUMN IF NOT EXISTS peer_key TEXT NOT NULL DEFAULT '';

ALTER TABLE push_digest
    ADD COLUMN IF NOT EXISTS peer_label TEXT NULL;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'uq_push_digest_motoboy_sub_tipo'
    ) THEN
        ALTER TABLE push_digest DROP CONSTRAINT uq_push_digest_motoboy_sub_tipo;
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'uq_push_digest_motoboy_sub_tipo_peer'
    ) THEN
        ALTER TABLE push_digest
            ADD CONSTRAINT uq_push_digest_motoboy_sub_tipo_peer
            UNIQUE (motoboy_id, sub_base, tipo, peer_key);
    END IF;
END $$;

COMMENT ON TABLE motoboy_rota_carga_eventos IS
    'Pedidos que entraram ou saíram da carga do motoboy após início da entrega.';

COMMIT;
