-- Onboarding do seller e catálogo do mapa de cobertura.
-- Aditiva e idempotente. Não edita migrations anteriores.

CREATE TABLE IF NOT EXISTS seller_convite (
    id BIGSERIAL PRIMARY KEY,
    sub_base TEXT NOT NULL,
    token TEXT NOT NULL,
    tipo TEXT NOT NULL,
    id_base BIGINT NULL REFERENCES base(id_base) ON DELETE CASCADE,
    oauth_state TEXT NULL,
    criado_por_user_id BIGINT NULL,
    expira_em TIMESTAMP NOT NULL,
    limite_usos INTEGER NULL,
    ativo BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_seller_convite_token
    ON seller_convite (token);
CREATE UNIQUE INDEX IF NOT EXISTS uq_seller_convite_oauth_state
    ON seller_convite (oauth_state)
    WHERE oauth_state IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_seller_convite_sub_base
    ON seller_convite (sub_base);
CREATE UNIQUE INDEX IF NOT EXISTS uq_seller_convite_autocadastro_ativo
    ON seller_convite (sub_base)
    WHERE ativo AND tipo = 'autocadastro';
CREATE UNIQUE INDEX IF NOT EXISTS uq_seller_convite_seller_ativo
    ON seller_convite (sub_base, id_base)
    WHERE ativo AND tipo = 'seller' AND id_base IS NOT NULL;

CREATE TABLE IF NOT EXISTS seller_convite_uso (
    id BIGSERIAL PRIMARY KEY,
    convite_id BIGINT NOT NULL REFERENCES seller_convite (id) ON DELETE CASCADE,
    sub_base TEXT NOT NULL,
    id_base BIGINT NULL REFERENCES base(id_base) ON DELETE SET NULL,
    uso_token TEXT NULL,
    oauth_state TEXT NULL,
    ip_origem TEXT NULL,
    aceite_privacidade_em TIMESTAMP NOT NULL,
    ml_autorizado BOOLEAN NOT NULL DEFAULT FALSE,
    shopee_autorizado BOOLEAN NOT NULL DEFAULT FALSE,
    portal_criado BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_seller_convite_uso_token
    ON seller_convite_uso (uso_token)
    WHERE uso_token IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_seller_convite_uso_oauth_state
    ON seller_convite_uso (oauth_state)
    WHERE oauth_state IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_seller_convite_uso_convite
    ON seller_convite_uso (convite_id);
CREATE INDEX IF NOT EXISTS ix_seller_convite_uso_ip_created
    ON seller_convite_uso (ip_origem, created_at);

CREATE TABLE IF NOT EXISTS cobertura_mapa_regiao (
    id BIGSERIAL PRIMARY KEY,
    codigo TEXT NOT NULL,
    nome TEXT NOT NULL,
    municipio TEXT NOT NULL,
    grupo TEXT NOT NULL,
    prefixos TEXT NOT NULL,
    svg_x INTEGER NOT NULL DEFAULT 0,
    svg_y INTEGER NOT NULL DEFAULT 0,
    svg_w INTEGER NOT NULL DEFAULT 40,
    svg_h INTEGER NOT NULL DEFAULT 28,
    ativo BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_cobertura_mapa_regiao_codigo
    ON cobertura_mapa_regiao (codigo);

COMMENT ON TABLE seller_convite IS 'Link de onboarding do seller: cadastro existente ou autocadastro.';
COMMENT ON TABLE seller_convite_uso IS 'Uso do link: auditoria, aceite, autenticação e portal.';
COMMENT ON TABLE cobertura_mapa_regiao IS 'Catálogo ROTEVO de regiões do mapa e prefixos de CEP de 3 dígitos.';
