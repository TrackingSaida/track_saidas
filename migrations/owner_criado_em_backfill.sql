-- Carga inicial de owner.criado_em. Não executar sem autorização explícita,
-- conferência do ambiente e do SELECT abaixo. Só preenche quando a data ainda é nula
-- e a sub_base coincide exatamente com o nome informado.

-- 1) Conferência: owners e nomes próximos
SELECT id_owner, sub_base, username, ativo, teste, criado_em
FROM owner
ORDER BY sub_base NULLS LAST, id_owner;

SELECT id_owner, sub_base, username, criado_em
FROM owner
WHERE sub_base IN (
    'Giro Express',
    'GG FLEX',
    'WS LIGEIRINHO',
    'Meba express',
    'JCM EXPRESS',
    'Elaia',
    'CPN FLEX',
    'Flash Flex',
    'MOVIX'
)
ORDER BY sub_base;

-- 2) Carga: um UPDATE por sub_base, só se criado_em ainda estiver nulo
UPDATE owner
SET criado_em = DATE '2025-11-17'
WHERE criado_em IS NULL
  AND sub_base = 'Giro Express';

UPDATE owner
SET criado_em = DATE '2026-11-12'
WHERE criado_em IS NULL
  AND sub_base = 'GG FLEX';

UPDATE owner
SET criado_em = DATE '2026-09-08'
WHERE criado_em IS NULL
  AND sub_base = 'WS LIGEIRINHO';

UPDATE owner
SET criado_em = DATE '2026-10-02'
WHERE criado_em IS NULL
  AND sub_base = 'Meba express';

UPDATE owner
SET criado_em = DATE '2026-10-12'
WHERE criado_em IS NULL
  AND sub_base = 'JCM EXPRESS';

UPDATE owner
SET criado_em = DATE '2026-12-02'
WHERE criado_em IS NULL
  AND sub_base = 'Elaia';

UPDATE owner
SET criado_em = DATE '2026-12-10'
WHERE criado_em IS NULL
  AND sub_base = 'CPN FLEX';

UPDATE owner
SET criado_em = DATE '2026-12-14'
WHERE criado_em IS NULL
  AND sub_base = 'Flash Flex';

UPDATE owner
SET criado_em = DATE '2026-12-12'
WHERE criado_em IS NULL
  AND sub_base = 'MOVIX';

-- 3) Resultado
SELECT id_owner, sub_base, criado_em
FROM owner
WHERE sub_base IN (
    'Giro Express',
    'GG FLEX',
    'WS LIGEIRINHO',
    'Meba express',
    'JCM EXPRESS',
    'Elaia',
    'CPN FLEX',
    'Flash Flex',
    'MOVIX'
)
ORDER BY sub_base;
