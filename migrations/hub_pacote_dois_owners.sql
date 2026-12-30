-- Pacote em dois Owners: unique por tenant, vínculo SUB_BASE e config da prova.
-- Aditiva e idempotente. Não edita hub_integracoes.sql.
-- Obrigatória antes do deploy deste código, mesmo com as flags do Hub desligadas.
-- O modelo já lê owner.ver_prova_entrega_coletora e a tabela hub_sub_base_vinculos.

DROP INDEX IF EXISTS uq_saidas_hub_shipment_id;
CREATE UNIQUE INDEX IF NOT EXISTS uq_saidas_sub_base_hub_shipment
    ON saidas(sub_base, hub_shipment_id) WHERE hub_shipment_id IS NOT NULL;

ALTER TABLE owner
    ADD COLUMN IF NOT EXISTS ver_prova_entrega_coletora BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE IF NOT EXISTS hub_sub_base_vinculos (
    id BIGSERIAL PRIMARY KEY,
    origem_sub_base TEXT NOT NULL,
    id_base BIGINT NULL REFERENCES base(id_base) ON DELETE SET NULL,
    nome TEXT NOT NULL,
    dest_sub_base TEXT NULL,
    token TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pendente',
    cep_inicio TEXT NULL,
    cep_fim TEXT NULL,
    created_by_user_id BIGINT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    accepted_at TIMESTAMP NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_hub_sub_base_vinculos_token
    ON hub_sub_base_vinculos(token);
CREATE INDEX IF NOT EXISTS ix_hub_sub_base_vinculos_origem
    ON hub_sub_base_vinculos(origem_sub_base);
CREATE INDEX IF NOT EXISTS ix_hub_sub_base_vinculos_dest
    ON hub_sub_base_vinculos(dest_sub_base);
CREATE UNIQUE INDEX IF NOT EXISTS uq_hub_sub_base_vinculos_origem_dest
    ON hub_sub_base_vinculos(origem_sub_base, dest_sub_base)
    WHERE dest_sub_base IS NOT NULL AND status = 'ativo';
