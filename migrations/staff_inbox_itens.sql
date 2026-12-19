-- Inbox de avisos do staff (admin/root/operador/coletador) na tela Avisos do app.
-- Aditiva e idempotente. Rodar ANTES do deploy da API.

BEGIN;

CREATE TABLE IF NOT EXISTS staff_inbox_itens (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    sub_base TEXT NOT NULL,
    kind TEXT NOT NULL,
    titulo TEXT NOT NULL,
    mensagem TEXT NOT NULL,
    lido_em TIMESTAMP WITHOUT TIME ZONE NULL,
    ref_tipo TEXT NULL,
    ref_id BIGINT NULL,
    codigo TEXT NULL,
    id_saida BIGINT NULL,
    payload_json TEXT NULL,
    chave_dedupe TEXT NULL,
    criado_em TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_staff_inbox_user_dia
    ON staff_inbox_itens (user_id, sub_base, criado_em DESC);

CREATE INDEX IF NOT EXISTS ix_staff_inbox_unread
    ON staff_inbox_itens (user_id, sub_base)
    WHERE lido_em IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_staff_inbox_dedupe
    ON staff_inbox_itens (user_id, sub_base, kind, chave_dedupe)
    WHERE chave_dedupe IS NOT NULL;

COMMENT ON TABLE staff_inbox_itens IS
    'Feed de notificações do staff no app: push operacional com marcar lido e limpar.';

COMMIT;
