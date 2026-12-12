-- Inbox unificada do motoboy (Avisos: comunicados, transferências, carga, atribuição).
-- Aditiva e idempotente. Rodar ANTES do deploy da API.

BEGIN;

CREATE TABLE IF NOT EXISTS motoboy_inbox_itens (
    id BIGSERIAL PRIMARY KEY,
    motoboy_id BIGINT NOT NULL REFERENCES motoboys(id_motoboy) ON DELETE CASCADE,
    sub_base TEXT NOT NULL,
    kind TEXT NOT NULL,
    titulo TEXT NOT NULL,
    mensagem TEXT NOT NULL,
    lido_em TIMESTAMP WITHOUT TIME ZONE NULL,
    ref_tipo TEXT NULL,
    ref_id BIGINT NULL,
    codigo TEXT NULL,
    id_saida BIGINT NULL,
    peer_nome TEXT NULL,
    payload_json TEXT NULL,
    criado_em TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_motoboy_inbox_motoboy_dia
    ON motoboy_inbox_itens (motoboy_id, sub_base, criado_em DESC);

CREATE INDEX IF NOT EXISTS ix_motoboy_inbox_unread
    ON motoboy_inbox_itens (motoboy_id, sub_base)
    WHERE lido_em IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_motoboy_inbox_dedupe
    ON motoboy_inbox_itens (motoboy_id, kind, ref_tipo, ref_id)
    WHERE ref_id IS NOT NULL AND ref_tipo IS NOT NULL;

COMMENT ON TABLE motoboy_inbox_itens IS
    'Feed unificado do motoboy: comunicados, transferências, carga e atribuições.';

COMMIT;
