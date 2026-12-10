-- Contato único por sub_base (owner), não global.
-- Idempotente. Para se houver duplicata na mesma sub_base.

DO $$
DECLARE
  dup_count integer;
BEGIN
  SELECT COUNT(*) INTO dup_count
  FROM (
    SELECT sub_base, contato
    FROM users
    WHERE contato IS NOT NULL
      AND btrim(contato) <> ''
      AND sub_base IS NOT NULL
      AND btrim(sub_base) <> ''
    GROUP BY sub_base, contato
    HAVING COUNT(*) > 1
  ) d;

  IF dup_count > 0 THEN
    RAISE EXCEPTION
      'users_contato_unique_por_sub_base: existem % grupos de contato duplicado na mesma sub_base. Corrija antes de aplicar a migration.',
      dup_count;
  END IF;
END $$;

ALTER TABLE users DROP CONSTRAINT IF EXISTS users_contato_unique;
DROP INDEX IF EXISTS users_contato_unique;

CREATE UNIQUE INDEX IF NOT EXISTS uq_users_sub_base_contato
  ON users (sub_base, contato)
  WHERE contato IS NOT NULL
    AND btrim(contato) <> ''
    AND sub_base IS NOT NULL
    AND btrim(sub_base) <> '';

COMMENT ON INDEX uq_users_sub_base_contato IS
  'Celular/contato único por sub_base (owner). O mesmo número pode existir em owners diferentes.';
