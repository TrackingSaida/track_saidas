# pedido_sincronizado.py - Pedidos importados das integrações (ML/Shopee) e regra de cobrança
"""
Com a flexibilização desligada, pedido sincronizado só é cobrado depois de coleta
explícita (Saida.id_coleta). Com HUB_FLEX_STAGES_ENABLED, também entra após
movimentação operacional real (entrada ou saída). Coleta implícita não cria coleta
nem cobrança de coleta. Nunca coletado/movimentado = não entra em cobrança.
"""
from __future__ import annotations

from sqlalchemy import and_, exists

from hub_flags import hub_flex_stages_enabled
from models import Saida, SaidaHistorico

EVENTOS_SYNC_INTEGRACAO = ("ml_int_sync", "shopee_int_sync")
EVENTOS_COPIA_DOIS_OWNERS = ("hub_copia_envio", "hub_transferencia_recebida")
EVENTOS_MOVIMENTO_OPERACIONAL = (
    "coleta_considerada_entrada",
    "coleta_considerada_saida",
    "entrada_base",
    "leitura_saida",
    "lido",
    "scan",
    "entregue",
    "criado_coleta",
    "coleta",
)
STATUS_AGUARDANDO_COLETA = "aguardando_coleta"

_EVENTOS_SYNC_SQL = ", ".join(f"'{e}'" for e in EVENTOS_SYNC_INTEGRACAO)
_EVENTOS_COPIA_SQL = ", ".join(f"'{e}'" for e in EVENTOS_COPIA_DOIS_OWNERS)
_EVENTOS_MOV_SQL = ", ".join(f"'{e}'" for e in EVENTOS_MOVIMENTO_OPERACIONAL)

SQL_SINCRONIZADO_NAO_COLETADO_LEGADO = (
    "(s.id_coleta IS NULL AND EXISTS (SELECT 1 FROM saida_historico hs "
    f"WHERE hs.id_saida = s.id_saida AND hs.evento IN ({_EVENTOS_SYNC_SQL})))"
)

SQL_SINCRONIZADO_NAO_COLETADO_FLEX = (
    "(s.id_coleta IS NULL AND EXISTS (SELECT 1 FROM saida_historico hs "
    f"WHERE hs.id_saida = s.id_saida AND hs.evento IN ({_EVENTOS_SYNC_SQL})) "
    "AND NOT EXISTS (SELECT 1 FROM saida_historico hm "
    f"WHERE hm.id_saida = s.id_saida AND hm.evento IN ({_EVENTOS_MOV_SQL})))"
)

SQL_COPIA_SEM_MOVIMENTO = (
    "(s.id_coleta IS NULL AND EXISTS (SELECT 1 FROM saida_historico hc "
    f"WHERE hc.id_saida = s.id_saida AND hc.evento IN ({_EVENTOS_COPIA_SQL})) "
    "AND NOT EXISTS (SELECT 1 FROM saida_historico hm "
    f"WHERE hm.id_saida = s.id_saida AND hm.evento IN ({_EVENTOS_MOV_SQL})))"
)


def sql_sincronizado_nao_coletado() -> str:
    """Fragmento SQL com a tabela saidas apelidada de s. Lê a flag no momento da consulta."""
    if hub_flex_stages_enabled():
        base = SQL_SINCRONIZADO_NAO_COLETADO_FLEX
    else:
        base = SQL_SINCRONIZADO_NAO_COLETADO_LEGADO
    return f"({base} OR {SQL_COPIA_SEM_MOVIMENTO})"


# Compatível com consumidores que ainda leem o nome antigo: avalia a flag na importação
# só como fallback. Consultas devem preferir sql_sincronizado_nao_coletado().
SQL_SINCRONIZADO_NAO_COLETADO = SQL_SINCRONIZADO_NAO_COLETADO_LEGADO


def sincronizado_nao_coletado():
    """Sincronizado sem coleta explícita; com flex, também sem entrada/saída reais.

    Cópia ou transferência da coletora não cobra até coleta, saída ou entrega.
    """
    from sqlalchemy import or_

    base = and_(
        Saida.id_coleta.is_(None),
        exists().where(
            SaidaHistorico.id_saida == Saida.id_saida,
            SaidaHistorico.evento.in_(EVENTOS_SYNC_INTEGRACAO),
        ),
    )
    if hub_flex_stages_enabled():
        base = and_(
            base,
            ~exists().where(
                SaidaHistorico.id_saida == Saida.id_saida,
                SaidaHistorico.evento.in_(EVENTOS_MOVIMENTO_OPERACIONAL),
            ),
        )
    copia = and_(
        Saida.id_coleta.is_(None),
        exists().where(
            SaidaHistorico.id_saida == Saida.id_saida,
            SaidaHistorico.evento.in_(EVENTOS_COPIA_DOIS_OWNERS),
        ),
        ~exists().where(
            SaidaHistorico.id_saida == Saida.id_saida,
            SaidaHistorico.evento.in_(EVENTOS_MOVIMENTO_OPERACIONAL),
        ),
    )
    return or_(base, copia)


def aguardando_coleta(status) -> bool:
    return (status or "").strip().lower() == STATUS_AGUARDANDO_COLETA
