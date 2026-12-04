-- Auditoria genérica de remoção de leitura (entrada/saída e demais fluxos que apagam a saída).
-- Coleta continua usando coleta_leitura_remocoes.

BEGIN;

CREATE TABLE IF NOT EXISTS leitura_remocoes (
    id BIGSERIAL PRIMARY KEY,
    sub_base TEXT NOT NULL,
    fluxo TEXT NOT NULL,
    id_saida BIGINT NOT NULL,
    codigo TEXT NOT NULL,
    servico TEXT NULL,
    base TEXT NULL,
    data_operacao DATE NULL,
    motoboy_id BIGINT NULL,
    operador_user_id BIGINT NULL,
    operador_username TEXT NULL,
    removido_por_user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    removido_por_username TEXT NOT NULL,
    efeito TEXT NOT NULL,
    motivo TEXT NULL,
    criado_em TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_leitura_remocoes_sub_saida
    ON leitura_remocoes (sub_base, id_saida);

CREATE INDEX IF NOT EXISTS ix_leitura_remocoes_sub_codigo
    ON leitura_remocoes (sub_base, codigo);

COMMIT;
