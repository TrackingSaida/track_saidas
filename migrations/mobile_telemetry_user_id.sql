-- Telemetria mobile: operador (admin/coletador) além de motoboy.
-- Aditiva e idempotente.
-- Obrigatória antes do deploy que grava telemetria de staff (senão 500).

BEGIN;

ALTER TABLE mobile_telemetry_events
    ALTER COLUMN motoboy_id DROP NOT NULL;

ALTER TABLE mobile_telemetry_events
    ADD COLUMN IF NOT EXISTS user_id BIGINT NULL;

CREATE INDEX IF NOT EXISTS ix_mobile_telemetry_events_user_id
    ON mobile_telemetry_events (user_id);

CREATE INDEX IF NOT EXISTS ix_mobile_telemetry_events_sub_user
    ON mobile_telemetry_events (sub_base, user_id);

ALTER TABLE mobile_telemetry_events
    DROP CONSTRAINT IF EXISTS ck_mobile_telemetry_actor;

ALTER TABLE mobile_telemetry_events
    ADD CONSTRAINT ck_mobile_telemetry_actor
    CHECK (motoboy_id IS NOT NULL OR user_id IS NOT NULL);

COMMIT;
