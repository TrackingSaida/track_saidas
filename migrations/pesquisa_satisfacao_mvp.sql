-- PRD-021: central de pesquisas de satisfação (MVP).
-- Aditiva e idempotente: não altera tabelas operacionais existentes.
-- Sem FK para users, motoboy, owner ou pedido.

CREATE TABLE IF NOT EXISTS pesquisa_resposta (
    id                      BIGSERIAL PRIMARY KEY,
    campanha_codigo         TEXT        NOT NULL,
    questionario_versao     TEXT        NOT NULL,
    perfil                  TEXT        NOT NULL,
    respostas               JSONB       NOT NULL,
    nps                     SMALLINT    NULL,
    nps_faixa               TEXT        NULL,
    csat                    TEXT        NULL,
    sistema_operacional     TEXT        NULL,
    reenvio                 BOOLEAN     NOT NULL DEFAULT FALSE,
    browser_token_hash      TEXT        NULL,
    ip_origem               TEXT        NULL,
    aceite_privacidade_em   TIMESTAMP   NOT NULL,
    created_at              TIMESTAMP   NOT NULL DEFAULT NOW(),
    CONSTRAINT ck_pesquisa_resposta_perfil
        CHECK (perfil IN ('admin', 'motoboy')),
    CONSTRAINT ck_pesquisa_resposta_nps
        CHECK (nps IS NULL OR (nps >= 0 AND nps <= 10)),
    CONSTRAINT ck_pesquisa_resposta_nps_faixa
        CHECK (nps_faixa IS NULL OR nps_faixa IN ('promotor', 'neutro', 'detrator'))
);

CREATE INDEX IF NOT EXISTS ix_pesquisa_resposta_campanha_perfil
    ON pesquisa_resposta (campanha_codigo, perfil, created_at DESC);

CREATE INDEX IF NOT EXISTS ix_pesquisa_resposta_nps
    ON pesquisa_resposta (campanha_codigo, perfil, nps)
    WHERE reenvio = FALSE;

CREATE INDEX IF NOT EXISTS ix_pesquisa_resposta_token
    ON pesquisa_resposta (campanha_codigo, perfil, browser_token_hash);

CREATE INDEX IF NOT EXISTS ix_pesquisa_resposta_ip_created
    ON pesquisa_resposta (ip_origem, created_at);

COMMENT ON TABLE pesquisa_resposta IS 'Respostas anônimas da pesquisa de satisfação ROTEVO (PRD-021).';

CREATE TABLE IF NOT EXISTS pesquisa_beta_contato (
    id                  BIGSERIAL PRIMARY KEY,
    resposta_id         BIGINT      NULL REFERENCES pesquisa_resposta (id) ON DELETE SET NULL,
    campanha_codigo     TEXT        NOT NULL,
    perfil              TEXT        NOT NULL,
    whatsapp            TEXT        NOT NULL,
    created_at          TIMESTAMP   NOT NULL DEFAULT NOW(),
    CONSTRAINT ck_pesquisa_beta_perfil
        CHECK (perfil IN ('admin', 'motoboy'))
);

CREATE INDEX IF NOT EXISTS ix_pesquisa_beta_campanha
    ON pesquisa_beta_contato (campanha_codigo, perfil, created_at DESC);

COMMENT ON TABLE pesquisa_beta_contato IS 'Contatos opt-in para testes beta da pesquisa (separados das respostas agregadas).';
