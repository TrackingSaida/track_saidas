-- Progresso do onboarding do seller: cadastro, pulos e CEP informado antes da loja.
-- Aditiva e idempotente. Não edita migrations anteriores.
-- Não aplicar no banco compartilhado de homologação/produção sem autorização.

ALTER TABLE seller_convite_uso
    ADD COLUMN IF NOT EXISTS cadastro_em TIMESTAMP NULL;

ALTER TABLE seller_convite_uso
    ADD COLUMN IF NOT EXISTS dados_pulado BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE seller_convite_uso
    ADD COLUMN IF NOT EXISTS portal_pulado BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE seller_convite_uso
    ADD COLUMN IF NOT EXISTS cep_informado TEXT NULL;

COMMENT ON COLUMN seller_convite_uso.cadastro_em IS 'Quando o seller salvou os dados complementares neste uso.';
COMMENT ON COLUMN seller_convite_uso.dados_pulado IS 'Seller pulou a etapa de dados complementares neste uso.';
COMMENT ON COLUMN seller_convite_uso.portal_pulado IS 'Seller pulou a criação da senha do portal neste uso.';
COMMENT ON COLUMN seller_convite_uso.cep_informado IS 'CEP opcional informado na cobertura, antes de existir o seller.';
