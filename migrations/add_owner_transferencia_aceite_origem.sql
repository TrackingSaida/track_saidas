-- Aceite do motoboy de origem na transferência entre motoboys (Políticas gerais).
-- Padrão desligado: a transferência volta a ser imediata até a base ligar a opção.
ALTER TABLE owner
ADD COLUMN IF NOT EXISTS transferencia_aceite_origem_habilitada BOOLEAN NOT NULL DEFAULT false;

COMMENT ON COLUMN owner.transferencia_aceite_origem_habilitada IS
  'Se true, motoboy só assume pedido já saído ou em rota de outro motoboy após o aceite do origem. Staff continua imediato.';
