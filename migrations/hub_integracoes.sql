-- Hub de Integrações: contas centrais, credenciais, associações, cobertura e envios canônicos.
-- Aditiva e idempotente. Não remove ml_conexoes nem shopee_tokens.
-- Obrigatória antes de ligar HUB_ACCOUNTS_ENABLED / HUB_SYNC_ENABLED / HUB_DISTRIBUTION_ENABLED.

CREATE TABLE IF NOT EXISTS integration_accounts (
    id BIGSERIAL PRIMARY KEY,
    provider TEXT NOT NULL,
    external_account_id TEXT NOT NULL,
    nickname TEXT NULL,
    status TEXT NOT NULL DEFAULT 'conectado',
    origem_sub_base TEXT NULL,
    last_sync_at TIMESTAMP NULL,
    last_error TEXT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_integration_accounts_provider_ext UNIQUE (provider, external_account_id)
);

CREATE TABLE IF NOT EXISTS integration_credentials (
    id BIGSERIAL PRIMARY KEY,
    account_id BIGINT NOT NULL REFERENCES integration_accounts(id) ON DELETE CASCADE,
    auth_type TEXT NOT NULL DEFAULT 'oauth',
    access_token_enc TEXT NOT NULL DEFAULT '',
    refresh_token_enc TEXT NOT NULL DEFAULT '',
    expires_at TIMESTAMP NULL,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_integration_credentials_account_auth UNIQUE (account_id, auth_type)
);
CREATE INDEX IF NOT EXISTS ix_integration_credentials_account_id ON integration_credentials(account_id);

CREATE TABLE IF NOT EXISTS integration_commercial_links (
    id BIGSERIAL PRIMARY KEY,
    account_id BIGINT NOT NULL REFERENCES integration_accounts(id) ON DELETE CASCADE,
    sub_base TEXT NOT NULL,
    id_base BIGINT NULL,
    status TEXT NOT NULL DEFAULT 'ativo',
    origem TEXT NOT NULL DEFAULT 'oauth',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_integration_links_account_sub_base UNIQUE (account_id, sub_base)
);
CREATE INDEX IF NOT EXISTS ix_integration_commercial_links_account_id ON integration_commercial_links(account_id);
CREATE INDEX IF NOT EXISTS ix_integration_commercial_links_sub_base ON integration_commercial_links(sub_base);
CREATE INDEX IF NOT EXISTS ix_integration_commercial_links_id_base ON integration_commercial_links(id_base);

CREATE TABLE IF NOT EXISTS integration_coverage_ranges (
    id BIGSERIAL PRIMARY KEY,
    account_id BIGINT NOT NULL REFERENCES integration_accounts(id) ON DELETE CASCADE,
    link_id BIGINT NOT NULL REFERENCES integration_commercial_links(id) ON DELETE CASCADE,
    cep_inicio TEXT NOT NULL,
    cep_fim TEXT NOT NULL,
    ativo BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_integration_coverage_ranges_account_id ON integration_coverage_ranges(account_id);
CREATE INDEX IF NOT EXISTS ix_integration_coverage_ranges_link_id ON integration_coverage_ranges(link_id);
CREATE INDEX IF NOT EXISTS ix_integration_coverage_account_ativo ON integration_coverage_ranges(account_id, ativo);

CREATE TABLE IF NOT EXISTS integration_auth_events (
    id BIGSERIAL PRIMARY KEY,
    account_id BIGINT NULL REFERENCES integration_accounts(id) ON DELETE SET NULL,
    sub_base TEXT NULL,
    evento TEXT NOT NULL,
    detalhe TEXT NULL,
    user_id BIGINT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_integration_auth_events_account_id ON integration_auth_events(account_id);

CREATE TABLE IF NOT EXISTS integration_coverage_events (
    id BIGSERIAL PRIMARY KEY,
    account_id BIGINT NOT NULL,
    link_id BIGINT NULL,
    sub_base TEXT NULL,
    evento TEXT NOT NULL,
    detalhe TEXT NULL,
    user_id BIGINT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_integration_coverage_events_account_id ON integration_coverage_events(account_id);

CREATE TABLE IF NOT EXISTS hub_shipments (
    id BIGSERIAL PRIMARY KEY,
    provider TEXT NOT NULL,
    account_id BIGINT NOT NULL REFERENCES integration_accounts(id) ON DELETE CASCADE,
    external_shipment_id TEXT NOT NULL,
    external_order_id TEXT NULL,
    tracking_code TEXT NULL,
    dest_cep TEXT NULL,
    dest_endereco TEXT NULL,
    status_externo TEXT NULL,
    distribution_status TEXT NOT NULL DEFAULT 'pending_coverage',
    owner_sub_base TEXT NULL,
    id_saida BIGINT NULL,
    payload_minimo TEXT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_hub_shipments_provider_account_ext UNIQUE (provider, account_id, external_shipment_id)
);
CREATE INDEX IF NOT EXISTS ix_hub_shipments_account_id ON hub_shipments(account_id);
CREATE INDEX IF NOT EXISTS ix_hub_shipments_tracking ON hub_shipments(tracking_code);
CREATE INDEX IF NOT EXISTS ix_hub_shipments_distribution ON hub_shipments(distribution_status);
CREATE INDEX IF NOT EXISTS ix_hub_shipments_owner ON hub_shipments(owner_sub_base);
CREATE INDEX IF NOT EXISTS ix_hub_shipments_id_saida ON hub_shipments(id_saida);

CREATE TABLE IF NOT EXISTS hub_scan_audit (
    id BIGSERIAL PRIMARY KEY,
    sub_base TEXT NULL,
    codigo TEXT NULL,
    motivo TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_hub_scan_audit_sub_base ON hub_scan_audit(sub_base);

ALTER TABLE saidas ADD COLUMN IF NOT EXISTS hub_shipment_id BIGINT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_saidas_hub_shipment_id
    ON saidas(hub_shipment_id) WHERE hub_shipment_id IS NOT NULL;

-- Sobreposição: exclusion GiST quando btree_gist existir; senão o backend faz lock + checagem.
DO $$
BEGIN
    CREATE EXTENSION IF NOT EXISTS btree_gist;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'ex_integration_coverage_no_overlap'
    ) THEN
        ALTER TABLE integration_coverage_ranges
            ADD COLUMN IF NOT EXISTS cep_span int8range;
        UPDATE integration_coverage_ranges
           SET cep_span = int8range(cep_inicio::bigint, cep_fim::bigint, '[]')
         WHERE cep_span IS NULL
           AND cep_inicio ~ '^[0-9]{8}$'
           AND cep_fim ~ '^[0-9]{8}$';
        ALTER TABLE integration_coverage_ranges
            ADD CONSTRAINT ex_integration_coverage_no_overlap
            EXCLUDE USING gist (
                account_id WITH =,
                cep_span WITH &&
            ) WHERE (ativo);
    END IF;
EXCEPTION
    WHEN OTHERS THEN
        RAISE NOTICE 'hub_integracoes: exclusion GiST indisponível (%). A validação transacional do backend permanece obrigatória.', SQLERRM;
END $$;
