-- Controle opcional: entrada só após coleta bipada. Default desligado.
-- Idempotente. Não altera ignorar_coleta nem entrada_obrigatoria_habilitada.

ALTER TABLE owner
ADD COLUMN IF NOT EXISTS exigir_coleta_antes_da_entrada BOOLEAN NOT NULL DEFAULT false;

COMMENT ON COLUMN owner.exigir_coleta_antes_da_entrada IS
  'Com coleta e entrada ativas: entrada só de pacote coletado; saída não aceita pular a entrada. Default false.';
