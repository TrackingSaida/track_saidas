-- Data de criação/início da parceria do owner. Sem default: o legado permanece nulo
-- até o root informar ou até a carga inicial.
-- Obrigatória antes do deploy que lê owner.criado_em.

ALTER TABLE owner
ADD COLUMN IF NOT EXISTS criado_em DATE NULL;

COMMENT ON COLUMN owner.criado_em IS
    'Data de criação da conta / início da parceria com o Rotevo. Nulo quando ainda não registrada.';
