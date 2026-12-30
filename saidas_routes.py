from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from typing import Optional, List, Dict, Any, Tuple
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)
from datetime import datetime, date, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Header
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, ConfigDict
from sqlalchemy import select, func, or_, exists, text
from sqlalchemy.orm import Session

from db import get_db
from db_utils import run_db_query_with_retry
from auth import get_current_user
from models import User, Saida, Coleta, Entregador, Owner, OwnerCobrancaItem, Motoboy, MotoboySubBase, SaidaHistorico, SaidaDetail, BasePreco
from saida_prerequisito import avaliar_prerequisito_saida
from entrega_audit_log import audit_entrega, norm_client_action_id
from saida_operacional_utils import (
    carregar_contexto_operacional,
    EVENTOS_ATRIBUICAO_VALIDOS,
    filtrar_saidas_por_periodo_operacional,
    resolver_chave_acao,
    rotulo_acao_evento,
    deve_excluir_saida_operacional,
    timestamp_dia_consulta_listagem,
    timestamp_operacional_saida,
    SaidaOperacionalContext,
)
from saidas_listar_service import (
    CRITERIO_DATA_ENTRADA,
    CRITERIO_DATA_LEITURA,
    CRITERIO_DATA_OPERACIONAL,
    timestamp_dentro_do_periodo,
    invalidate_listar_cache,
    listar_saidas_paginado,
    normalizar_criterio_data,
    _localizar_avulso_variants,
    _orm_localizar_avulso_exists,
    _orm_localizar_detail_exists,
    _orm_localizar_ml_id,
)
from saidas_exportar_service import (
    MAX_EXPORTAR_LIMIT,
    ExportarSaidasError,
    content_disposition,
    gerar_arquivo,
    validar_total_exportacao,
)
from codigo_normalizer import canonicalize_servico, normalize_codigo
from saida_historico_service import SaidaHistoricoItemOut, listar_historico_saida
from pacote_g_categorias import (
    aplicar_categoria_saida,
    garantir_categoria_padrao,
    nomes_por_categoria,
    padrao_id_ou_none,
)
from saida_status_finalizado_pure import (
    aplicar_flag_cancelado_cobranca,
    mensagem_bloqueio_cancelado,
    pode_alterar_pedido_cancelado,
    resolver_status_antes_do_cancelamento,
)
from pedido_campos_obrigatorios_service import (
    validate_campos_obrigatorios_conclusao,
    raise_if_campos_obrigatorios_faltando,
)
from log_leitura_service import registrar_log_leitura_critico
from leitura_manual_auth import ensure_manual_code_entry_allowed, raise_if_selecao_sem_registro
from qr_payload_utils import apply_qr_payload_if_needed, qr_flags_for_response, should_store_qr_payload_raw
from ausencia_bloqueio_service import (
    EVENTO_LIBERACAO,
    raise_if_bloqueado_ausencias,
    snapshot_bloqueio_ausencias,
)
from saida_historico_service import build_ausencia_historico_payload
from saida_sessao_service import (
    STATUS_AGUARDANDO_CONFIRMACAO,
    exigir_confirmacao_saidas,
    fluxo_confirmacao_ativo,
    incluir_saida_na_sessao,
)
from upload_storage_utils import (
    MAX_FOTOS_POR_EVENTO_TENTATIVA,
    build_foto_item,
    count_fotos_for_evento_tentativa,
    extract_foto_keys,
    find_foto_item,
    parse_foto_items,
    serialize_foto_items,
)


def _enqueue_atribuicao_push_externa(
    db: Session,
    *,
    current_user: User,
    sub_base: Optional[str],
    motoboy_id: Optional[int],
    codigo: Optional[str] = None,
    id_saida: Optional[int] = None,
    saida: Optional[Saida] = None,
    motoboy_origem_id: Optional[int] = None,
) -> None:
    """Push quando staff atribui pacote (código/label + ação + autor)."""
    if not motoboy_id or not sub_base:
        return
    try:
        role = int(getattr(current_user, "role", 0) or 0)
    except (TypeError, ValueError):
        role = 0
    if role == 4:
        return
    try:
        from saida_transferencia_service import eh_staff_role, notificar_atribuicao_staff
        from rota_carga_aviso_service import (
            avisar_pedido_entrou_na_rota,
            motoboy_em_entrega,
        )

        codigo_limpo = (codigo or "").strip() or (
            str(id_saida) if id_saida is not None else None
        )
        # Sessão AGUARDANDO: push de atribuição só no Finalizar leitura (staff/motoboy).
        if saida is not None:
            st = normalizar_status_saida(getattr(saida, "status", None))
            if st == STATUS_AGUARDANDO_CONFIRMACAO_SAIDA or st == STATUS_AGUARDANDO_CONFIRMACAO:
                return
        if eh_staff_role(role) and saida is not None:
            notificar_atribuicao_staff(
                db,
                sub_base=sub_base,
                saida=saida,
                autor_user_id=getattr(current_user, "id", None),
                motoboy_destino_id=int(motoboy_id),
                motoboy_origem_id=motoboy_origem_id,
            )
            db.commit()
            return
        if motoboy_em_entrega(db, motoboy_id=int(motoboy_id), sub_base=sub_base):
            avisar_pedido_entrou_na_rota(
                db,
                motoboy_destino_id=int(motoboy_id),
                sub_base=sub_base,
                id_saida=id_saida if id_saida is not None else getattr(saida, "id_saida", None),
                codigo=codigo_limpo,
                ator_user_id=getattr(current_user, "id", None),
                ator_motoboy_id=getattr(current_user, "motoboy_id", None),
            )
            db.commit()
            return

        from push_notification_service import enqueue_pacotes_atribuidos

        enqueue_pacotes_atribuidos(
            db,
            motoboy_id=int(motoboy_id),
            sub_base=sub_base,
            codigo=codigo_limpo,
        )
        db.commit()
    except Exception:
        # Não relança: a saída já foi commitada. Rollback só limpa a Session
        # para a montagem da resposta da leitura continuar.
        logger.exception("enqueue_atribuicao_push_failed motoboy_id=%s", motoboy_id)
        try:
            db.rollback()
        except Exception:
            pass


def _avisar_carga_rota_se_aplicavel(
    db: Session,
    *,
    sub_base: Optional[str],
    id_saida: Optional[int],
    codigo: Optional[str],
    motoboy_anterior_id: Optional[int],
    motoboy_novo_id: Optional[int],
    current_user: User,
    status_anterior: Optional[str] = None,
) -> Dict[str, bool]:
    try:
        from rota_carga_aviso_service import avisar_mudanca_carga_rota

        codigo_limpo = (codigo or "").strip() or (
            str(id_saida) if id_saida is not None else None
        )
        return avisar_mudanca_carga_rota(
            db,
            sub_base=sub_base,
            id_saida=id_saida,
            codigo=codigo_limpo,
            motoboy_anterior_id=motoboy_anterior_id,
            motoboy_novo_id=motoboy_novo_id,
            ator_user_id=getattr(current_user, "id", None),
            ator_motoboy_id=getattr(current_user, "motoboy_id", None),
            status_anterior=status_anterior,
        )
    except Exception:
        logger.exception(
            "aviso_carga_rota_failed id_saida=%s anterior=%s novo=%s",
            id_saida,
            motoboy_anterior_id,
            motoboy_novo_id,
        )
        return {"saiu": False, "entrou": False}


def remove_delivery_from_open_routes(*args, **kwargs):
    """Import tardio evita ciclo saidas_routes <-> active_route_sync."""
    from active_route_sync import remove_delivery_from_open_routes as _remove

    return _remove(*args, **kwargs)


def encerrar_item_da_operacao_anterior(*args, **kwargs):
    """Único fluxo de cancelamento, desatribuição e reatribuição com rota aberta."""
    from active_route_sync import encerrar_item_da_operacao_anterior as _encerrar

    return _encerrar(*args, **kwargs)


# ============================================================
# ROTAS DE SAÍDAS
# ============================================================

router = APIRouter(prefix="/saidas", tags=["Saídas"])
pedidos_router = APIRouter(prefix="/pedidos", tags=["Pedidos"])
MAX_IDS_POR_LOTE = 5000
OPERACAO_TZ = ZoneInfo("America/Sao_Paulo")


def _hoje_operacional() -> date:
    return datetime.now(OPERACAO_TZ).date()


# ============================================================
# SCHEMAS
# ============================================================

class SaidaCreate(BaseModel):
    entregador_id: Optional[int] = None
    entregador: Optional[str] = None
    codigo: str = Field(min_length=1)
    servico: str = Field(min_length=1)
    status: Optional[str] = None
    qr_payload_raw: Optional[str] = None  # Payload bruto do QR (ML) para etiqueta reconhecível


class SaidaExportarIn(BaseModel):
    formato: str
    colunas: Optional[List[str]] = None
    de: Optional[date] = None
    ate: Optional[date] = None
    criterio_data: Optional[str] = None
    base: Optional[str] = None
    entregador: Optional[str] = None
    status: Optional[List[str]] = None
    servico: Optional[List[str]] = None
    acao: Optional[List[str]] = None
    localizar: Optional[str] = None
    codigo: Optional[str] = None
    codigo_exato: bool = False
    somente_g: Optional[bool] = None
    categoria_g_id: Optional[int] = None


class SaidaOut(BaseModel):
    id_saida: int
    timestamp: datetime
    data: date
    sub_base: Optional[str]
    username: Optional[str]
    entregador: Optional[str]
    motoboy_id: Optional[int] = None
    repasse_base_id: Optional[int] = None
    repasse_base_nome: Optional[str] = None
    data_hora_entrega: Optional[datetime] = None
    codigo: Optional[str]
    servico: Optional[str]
    status: Optional[str]
    base: Optional[str] = None
    is_grande: bool = False
    categoria_g_id: Optional[int] = None
    qr_atualizado: Optional[bool] = None
    qr_alerta: Optional[bool] = None
    qr_alerta_mensagem: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)


class SaidaGridItem(BaseModel):
    id_saida: int
    timestamp: datetime
    username: Optional[str]
    entregador: Optional[str]
    motoboy_id: Optional[int] = None
    codigo: Optional[str]
    servico: Optional[str]
    status: Optional[str]
    base: Optional[str] = None
    is_grande: bool = False
    model_config = ConfigDict(from_attributes=True)


class SaidaUpdate(BaseModel):
    entregador_id: Optional[int] = None
    entregador: Optional[str] = None
    motoboy_id: Optional[int] = None
    repasse_base_id: Optional[int] = None
    status: Optional[str] = None
    codigo: Optional[str] = None
    servico: Optional[str] = None
    base: Optional[str] = None
    is_grande: Optional[bool] = None  # apenas admin, root ou operador (role 0,1,2) podem alterar
    # Categoria do pacote G; null explícito remove o G. Tem prioridade sobre is_grande.
    categoria_g_id: Optional[int] = None
    reverter_cancelamento: Optional[bool] = False


class SaidaLerIn(BaseModel):
    """Payload para POST /saidas/ler — leitura unificada (1 SELECT + 1 INSERT ou UPDATE)."""
    codigo: str = Field(min_length=1)
    entregador_id: Optional[int] = None
    entregador: Optional[str] = None
    motoboy_id: Optional[int] = None  # Prioridade sobre entregador_id quando preenchido
    repasse_base_id: Optional[int] = None  # Base que entrega; exclusivo com motoboy_id
    servico: str = Field(min_length=1)
    # Quando True e código não existe: permite registrar com status "não coletado" mesmo com ignorar_coleta=False
    registrar_nao_coletado: bool = False
    qr_payload_raw: Optional[str] = None  # Payload bruto do QR (ML) para etiqueta reconhecível
    origem: Optional[str] = "manual"  # camera | manual | selecao — motoboy precisa de permissão para manual
    id_vinculo_sub_base: Optional[int] = None  # Saída para SUB_BASE ROTEVO: transfere sem motoboy


class ConfirmarNovaSaidaMesmoEntregadorIn(BaseModel):
    id_saida: int
    motoboy_id: Optional[int] = None
    entregador_id: Optional[int] = None
    entregador: Optional[str] = None
    repasse_base_id: Optional[int] = None
    origem: str = "web"


class LancarAvulsoIn(BaseModel):
    identificacao: Optional[str] = Field(default=None, max_length=32)
    quantidade: int = Field(default=1, ge=1, le=50)
    campos: Optional[Dict[str, Any]] = None
    motivo_excepcional: Optional[str] = Field(default=None, max_length=500)
    entregador_id: Optional[int] = None
    entregador: Optional[str] = None
    motoboy_id: Optional[int] = None
    repasse_base_id: Optional[int] = None
    # Foto(s) do lançamento (presign pending); obrigatória(s) se avulso_exige_foto.
    foto_object_key: Optional[str] = Field(default=None, max_length=500)
    photo_id: Optional[str] = Field(default=None, max_length=80)
    foto_object_keys: Optional[List[str]] = None
    photo_ids: Optional[List[str]] = None


class LancarAvulsoOut(BaseModel):
    quantidade_criada: int
    codigos: List[str]
    saidas: List[dict]
    mensagem: str
    avulso_exige_foto: bool = False
    lote_id: Optional[int] = None
    labels: List[str] = Field(default_factory=list)
    criado_excepcional: bool = False


class SaidaDetailOut(BaseModel):
    """Campos de saidas_detail para GET /saidas/{id_saida}."""
    id_saida: int
    # Nulo enquanto o pacote aguarda coleta (ex.: importado do Mercado Livre).
    id_entregador: Optional[int] = None
    status: Optional[str] = None
    tentativa: Optional[int] = None
    motivo_ocorrencia: Optional[str] = None
    observacao_ocorrencia: Optional[str] = None
    tipo_recebedor: Optional[str] = None
    nome_recebedor: Optional[str] = None
    tipo_documento: Optional[str] = None
    numero_documento: Optional[str] = None
    observacao_entrega: Optional[str] = None
    dest_nome: Optional[str] = None
    dest_rua: Optional[str] = None
    dest_numero: Optional[str] = None
    dest_complemento: Optional[str] = None
    dest_bairro: Optional[str] = None
    dest_cidade: Optional[str] = None
    dest_estado: Optional[str] = None
    dest_cep: Optional[str] = None
    dest_contato: Optional[str] = None
    endereco_formatado: Optional[str] = None
    endereco_origem: Optional[str] = None
    foto_urls: Optional[List[str]] = None
    # Fotos tipadas para timeline (evento/tentativa); foto_urls permanece para compatibilidade.
    fotos: Optional[List[Dict[str, Any]]] = None
    model_config = ConfigDict(from_attributes=True)


class SaidaDetalheCompletoOut(BaseModel):
    """Resposta de GET /saidas/{id_saida}: saida + detail."""
    id_saida: int
    timestamp: datetime
    data: date
    sub_base: Optional[str] = None
    username: Optional[str] = None
    entregador: Optional[str] = None
    motoboy_id: Optional[int] = None
    repasse_base_id: Optional[int] = None
    repasse_base_nome: Optional[str] = None
    data_hora_entrega: Optional[datetime] = None
    ausencias_total: int = 0
    bloqueado_ausencias: bool = False
    codigo: Optional[str] = None
    # Identificação amigável (campos usar_na_identificacao); AVULSO-* fica em codigo.
    codigo_exibicao: Optional[str] = None
    servico: Optional[str] = None
    status: Optional[str] = None
    base: Optional[str] = None
    is_grande: bool = False
    categoria_g_id: Optional[int] = None
    categoria_g_nome: Optional[str] = None
    categoria_g_atualizado_em: Optional[datetime] = None
    categoria_g_atualizado_por: Optional[str] = None
    ml_shipment_id: Optional[int] = None
    ml_order_id: Optional[int] = None
    ml_pack_id: Optional[int] = None
    shopee_order_sn: Optional[str] = None
    plataforma_cancelado_em: Optional[datetime] = None
    data_venda: Optional[datetime] = None
    # Conta ML/loja Shopee vinculada ao seller (base) da saída, na mesma sub_base.
    conta_nickname: Optional[str] = None
    detail: Optional[SaidaDetailOut] = None
    coletora_entrega: Optional[Dict[str, Any]] = None
    model_config = ConfigDict(from_attributes=True)


# ============================================================
# HELPERS
# ============================================================

def _normalizar_nome(s: str) -> str:
    """Lower + unaccent para comparação de nome de entregador."""
    s = (s or "").strip().lower()
    s = unicodedata.normalize("NFD", s)
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


# Status canônicos do fluxo motoboy (armazenados em maiúsculas)
STATUS_SAIU_PARA_ENTREGA = "SAIU_PARA_ENTREGA"
STATUS_AGUARDANDO_CONFIRMACAO_SAIDA = "AGUARDANDO_CONFIRMACAO_SAIDA"
_PENDING_AVULSO_KEY_RE = re.compile(
    r"^saida/pending/lancar_avulso/[a-fA-F0-9]{16,64}\.(jpg|jpeg|png|gif|webp)$"
)
STATUS_EM_ROTA = "EM_ROTA"
STATUS_ENTREGUE = "ENTREGUE"
STATUS_AUSENTE = "AUSENTE"
STATUS_CANCELADO = "CANCELADO"
STATUS_ENCERRADO_SISTEMA = "ENCERRADO_SISTEMA"
STATUS_NA_BASE = "NA_BASE"
STATUS_ENVIADO_PARA_BASE = "ENVIADO_PARA_BASE"


def normalizar_status_saida(raw: Optional[str]) -> str:
    """Status canônico. Aceita novos status (motoboy) e legado (saiu, cancelado, etc.)."""
    s = (raw or "").strip()
    if not s:
        return "saiu"
    lower = s.lower()
    # Legado
    if lower in ("saiu", "saiu para entrega", "saiu pra entrega"):
        return "saiu"
    if lower in ("cancelado", "cancelada"):
        return STATUS_CANCELADO
    if lower in ("coletado", "coletada"):
        return "coletado"
    if lower == "aguardando_coleta":
        return "aguardando_coleta"
    if lower in ("enviado_sub_base", "enviado à sub-base", "enviado a sub-base"):
        return "ENVIADO_SUB_BASE"
    if lower in ("enviado_para_base", "enviado para a base", "enviado para base"):
        return STATUS_ENVIADO_PARA_BASE
    if lower in ("recebido_transportadora", "recebido da transportadora"):
        return "RECEBIDO_TRANSPORTADORA"
    if lower in ("não coletado", "nao coletado", "não coletada", "nao coletada"):
        return "não coletado"
    if lower in ("na_base", "na base"):
        return STATUS_NA_BASE
    if lower in ("etiquetado",):
        return "ETIQUETADO"
    # Novos status motoboy (aceitar em maiúsculas ou lowercase)
    if lower in ("saiu_para_entrega", "saiu para entrega"):
        return STATUS_SAIU_PARA_ENTREGA
    if lower in ("aguardando_confirmacao_saida", "aguardando confirmação de saída"):
        return STATUS_AGUARDANDO_CONFIRMACAO_SAIDA
    if lower == "em_rota":
        return STATUS_EM_ROTA
    if lower == "entregue":
        return STATUS_ENTREGUE
    if lower == "ausente":
        return STATUS_AUSENTE
    if lower == "cancelado":
        return STATUS_CANCELADO
    if lower in ("encerrado", "encerrado_sistema", "encerrado pelo sistema", "encerrado_pelo_sistema"):
        return STATUS_ENCERRADO_SISTEMA
    return s


def _status_ja_em_rota_ou_saida(status_norm: str) -> bool:
    """
    True quando o pacote já saiu / está em rota com um entregador.
    Nesses estados, leitura por outro motoboy deve retornar 409 TROCA_ENTREGADOR
    (o ramo legado só checava status_norm == 'saiu' e ignorava SAIU_PARA_ENTREGA / EM_ROTA).
    """
    if status_norm == "saiu":
        return True
    if status_norm in (
        STATUS_SAIU_PARA_ENTREGA,
        STATUS_EM_ROTA,
        STATUS_AGUARDANDO_CONFIRMACAO_SAIDA,
        STATUS_ENVIADO_PARA_BASE,
    ):
        return True
    return False


def _status_esta_finalizado(status_norm: str) -> bool:
    return status_norm in {STATUS_ENTREGUE, STATUS_CANCELADO}


def _status_finalizado_detail(saida: Saida, status_norm: Optional[str] = None) -> dict:
    status_atual = status_norm or normalizar_status_saida(saida.status)
    return {
        "code": "STATUS_FINALIZADO",
        "id_saida": saida.id_saida,
        "status_atual": status_atual,
        "message": f"Pedido com status finalizado: {status_atual}.",
        "entregador_atual": saida.entregador,
    }


def _validar_alteracao_saida_finalizada(
    obj: Saida,
    status_anterior: str,
    payload: SaidaUpdate,
    current_user: Optional[User] = None,
) -> None:
    """Bloqueia alterações inválidas em status finalizado.

    Exceções:
    - ENTREGUE → CANCELADO ou reatribuição;
    - CANCELADO → alteração por root/admin (reverter cancelamento indevido).
    """
    if not _status_esta_finalizado(status_anterior):
        return
    if status_anterior == STATUS_CANCELADO:
        if pode_alterar_pedido_cancelado(getattr(current_user, "role", None)):
            return
        detail = dict(_status_finalizado_detail(obj, status_anterior))
        detail["message"] = mensagem_bloqueio_cancelado()
        raise HTTPException(status_code=422, detail=detail)
    if status_anterior == STATUS_ENTREGUE:
        cancelando = (
            payload.status is not None
            and normalizar_status_saida(payload.status) == STATUS_CANCELADO
        )
        reatribuindo = (
            payload.motoboy_id is not None
            and int(payload.motoboy_id) != int(obj.motoboy_id or 0)
        )
        if payload.status is not None and not cancelando:
            raise HTTPException(status_code=422, detail=_status_finalizado_detail(obj, status_anterior))
        if not cancelando and not reatribuindo:
            has_other = any(
                [
                    payload.codigo is not None,
                    payload.servico is not None,
                    payload.base is not None,
                    payload.is_grande is not None,
                    "categoria_g_id" in payload.model_fields_set,
                    payload.entregador_id is not None,
                    payload.entregador is not None and (payload.entregador or "").strip(),
                    payload.motoboy_id is not None,
                ]
            )
            if has_other:
                raise HTTPException(status_code=422, detail=_status_finalizado_detail(obj, status_anterior))
        return
    raise HTTPException(status_code=422, detail=_status_finalizado_detail(obj, status_anterior))


def _aplicar_detail_reatribuicao_entregue(
    db: Session,
    id_saida: int,
    motoboy_id: int,
    status_novo: str,
) -> None:
    detail = db.scalar(
        select(SaidaDetail)
        .where(SaidaDetail.id_saida == id_saida)
        .order_by(SaidaDetail.id_detail.desc())
        .limit(1)
    )
    if detail:
        detail.status = status_novo
        detail.id_entregador = motoboy_id
        detail.tentativa = (detail.tentativa or 1) + 1
    else:
        db.add(
            SaidaDetail(
                id_saida=id_saida,
                id_entregador=motoboy_id,
                status=status_novo,
                tentativa=2,
            )
        )


def _aplicar_cobranca_por_status_cancelamento(
    db: Session,
    id_saida: int,
    status_anterior: str,
    status_novo: str,
) -> None:
    """Marca/desmarca cobrança ao cancelar ou reabrir pedido cancelado.

    Itens já fechados não são reabertos: o período financeiro permanece intacto.
    """
    if status_anterior == status_novo:
        return
    if status_novo != STATUS_CANCELADO and status_anterior != STATUS_CANCELADO:
        return
    itens = db.scalars(
        select(OwnerCobrancaItem).where(OwnerCobrancaItem.id_saida == id_saida)
    ).all()
    aplicar_flag_cancelado_cobranca(itens, status_anterior, status_novo)


def _resolver_status_para_reverter_cancelamento(
    db: Session,
    obj: Saida,
    status_anterior: str,
    current_user: User,
) -> str:
    if status_anterior != STATUS_CANCELADO:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "STATUS_NAO_CANCELADO",
                "id_saida": obj.id_saida,
                "status_atual": status_anterior,
                "message": "Só é possível reverter o status de um pedido cancelado.",
            },
        )
    if not pode_alterar_pedido_cancelado(getattr(current_user, "role", None)):
        detail = dict(_status_finalizado_detail(obj, status_anterior))
        detail["message"] = mensagem_bloqueio_cancelado()
        raise HTTPException(status_code=422, detail=detail)
    historico = listar_historico_saida(db, obj.id_saida)
    restaurado = resolver_status_antes_do_cancelamento(historico)
    return restaurado or "saiu"


def _evento_status_manual(status_norm: str) -> Optional[str]:
    if status_norm == STATUS_CANCELADO:
        return "cancelado"
    if status_norm == STATUS_ENTREGUE:
        return "entregue"
    if status_norm == STATUS_AUSENTE:
        return "ausente"
    if status_norm in ("coletado",):
        return "status_coletado_manual"
    if status_norm in ("não coletado", "nao coletado"):
        return "status_nao_coletado_manual"
    if status_norm in ("saiu", STATUS_SAIU_PARA_ENTREGA):
        return "status_saiu_manual"
    return None


def _ctx_data_operacional(saida: Saida, ctx_map: dict[int, object]) -> date:
    ctx = ctx_map.get(int(saida.id_saida))
    op_ts = getattr(ctx, "operacional_ts", None) if ctx else None
    base_ts = op_ts or getattr(saida, "timestamp", None)
    if base_ts is not None:
        return base_ts.date()
    return getattr(saida, "data", None) or _hoje_operacional()


def _montar_payload_nova_saida_mesmo_entregador(
    *,
    data_operacional_anterior: date,
    data_operacional_nova: date,
    id_motoboy: Optional[int],
    confirmado_por: Optional[str],
    origem: str,
    data_hora_confirmacao: datetime,
) -> str:
    payload = {
        "tipo_evento": "nova_saida_mesmo_entregador",
        "data_operacional_anterior": data_operacional_anterior.isoformat(),
        "data_operacional_nova": data_operacional_nova.isoformat(),
        "id_motoboy": int(id_motoboy) if id_motoboy is not None else None,
        "confirmado_por": confirmado_por or "",
        "origem": origem or "desconhecida",
        "data_hora_confirmacao": data_hora_confirmacao.isoformat(sep=" ", timespec="seconds"),
    }
    return json.dumps(payload, ensure_ascii=False)


def _resolve_entregador(
    db: Session,
    sub_base: str,
    entregador_id: Optional[int] = None,
    entregador_nome: Optional[str] = None,
) -> tuple[int, str]:
    """
    Retorna (id_entregador, nome). Prioriza entregador_id.
    Levanta HTTPException 422 se não encontrar ou nenhum dado enviado.
    """
    if entregador_id is not None:
        ent = db.get(Entregador, entregador_id)
        if not ent or ent.sub_base != sub_base:
            raise HTTPException(
                status_code=422,
                detail={"code": "ENTREGADOR_INVALIDO", "message": "Entregador não encontrado ou não pertence à sua base."},
            )
        return ent.id_entregador, (ent.nome or "").strip()

    if entregador_nome and entregador_nome.strip():
        nome_busca = _normalizar_nome(entregador_nome)
        ent = db.scalar(
            select(Entregador).where(
                Entregador.sub_base == sub_base,
                func.lower(func.unaccent(Entregador.nome)) == nome_busca,
            )
        )
        if ent:
            return ent.id_entregador, (ent.nome or "").strip()
        raise HTTPException(
            status_code=422,
            detail={"code": "ENTREGADOR_NAO_ENCONTRADO", "message": "Entregador não encontrado pelo nome."},
        )

    raise HTTPException(
        status_code=422,
        detail={"code": "ENTREGADOR_OBRIGATORIO", "message": "Informe entregador_id ou entregador (nome)."},
    )


def _get_motoboy_nome(db: Session, motoboy: Motoboy) -> str:
    """Retorna nome do motoboy (User) para exibição."""
    from motoboy_nome_utils import get_motoboy_display_name
    return get_motoboy_display_name(db, motoboy=motoboy)


def _resolve_motoboy_for_subbase(db: Session, sub_base: str, motoboy_id: int) -> Motoboy:
    """Retorna o Motoboy se existir e estiver vinculado à sub_base. Levanta 422 caso contrário."""
    motoboy = db.get(Motoboy, motoboy_id)
    if not motoboy:
        raise HTTPException(
            status_code=422,
            detail={"code": "MOTOBOY_NAO_ENCONTRADO", "message": "Motoboy não encontrado."},
        )
    vinculado = db.scalar(
        select(MotoboySubBase).where(
            MotoboySubBase.motoboy_id == motoboy_id,
            MotoboySubBase.sub_base == sub_base,
            MotoboySubBase.ativo.is_(True),
        )
    )
    if not vinculado:
        raise HTTPException(
            status_code=422,
            detail={"code": "MOTOBOY_NAO_VINCULADO", "message": "Motoboy não vinculado a esta sub_base."},
        )
    return motoboy


def _get_owned_saida(db: Session, sub_base: str, id_saida: int) -> Saida:
    obj = db.get(Saida, id_saida)
    if not obj or obj.sub_base != sub_base:
        raise HTTPException(
            status_code=404,
            detail={"code": "SAIDA_NOT_FOUND", "message": "Saída não encontrada."}
        )
    return obj


def _ensure_motoboy_owns_saida(current_user: User, saida: Saida) -> None:
    """Motoboy só opera saídas atribuídas a ele; staff segue com escopo de sub_base."""
    role = getattr(current_user, "role", None)
    if role != 4:
        return
    motoboy_id = getattr(current_user, "motoboy_id", None)
    from saida_operacional_pure import (
        MENSAGEM_ACAO_PEDIDO_OBSOLETA,
        classificar_acao_obsoleta,
    )

    motivo = classificar_acao_obsoleta(
        status=saida.status,
        motoboy_id=saida.motoboy_id,
        ator_motoboy_id=motoboy_id,
    )
    dono = (
        motoboy_id is not None
        and saida.motoboy_id is not None
        and int(saida.motoboy_id) == int(motoboy_id)
    )
    if motivo and not dono:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "ACAO_PEDIDO_OBSOLETA",
                "reason": motivo,
                "message": MENSAGEM_ACAO_PEDIDO_OBSOLETA,
            },
        )


def _check_delete_window_or_409(ts: datetime):
    if ts is None or datetime.utcnow() - ts > timedelta(days=1):
        raise HTTPException(
            409,
            {"code": "DELETE_WINDOW_EXPIRED", "message": "Janela para exclusão expirada."}
        )


def _should_store_qr_payload_raw(servico: str, qr_raw: Optional[str]) -> bool:
    """Compat: delega ao helper compartilhado (Mercado Livre / etiqueta)."""
    return should_store_qr_payload_raw(servico, qr_raw)


def _saida_out_com_qr(row: Saida, qr_result: Optional[dict] = None, db: Optional[Session] = None) -> dict:
    data = SaidaOut.model_validate(row).model_dump(mode="json")
    if qr_result:
        data.update(qr_flags_for_response(qr_result))
    if db is not None and getattr(row, "repasse_base_id", None) is not None:
        data["repasse_base_nome"] = _nome_base_repasse(db, int(row.repasse_base_id))
    return data


def _normalizar_label_avulso(label: Optional[str]) -> str:
    raw = unicodedata.normalize("NFD", (label or "").strip().upper())
    ascii_only = "".join(c for c in raw if unicodedata.category(c) != "Mn")
    ascii_only = re.sub(r"[^A-Z0-9]+", "-", ascii_only).strip("-")
    ascii_only = re.sub(r"-{2,}", "-", ascii_only)
    # Novos labels limitados a 24 chars para manter legibilidade no mobile.
    return ascii_only[:24]


def _next_avulso_seq(db: Session) -> int:
    return int(db.execute(text("SELECT nextval('avulso_codigo_seq')")).scalar_one())


def _gerar_codigo_avulso(db: Session, label_norm: str) -> str:
    while True:
        seq = _next_avulso_seq(db)
        sufixo = f"{seq:06d}"
        codigo = f"AVULSO-{label_norm}-{sufixo}" if label_norm else f"AVULSO-{sufixo}"
        # Checagem global (sem sub_base): avulso_codigo_seq é cluster-wide; garante unicidade do código gerado.
        # TODO: remover SELECT defensivo e confiar em sequence + constraint UNIQUE quando existir.
        existe = db.scalar(select(Saida.id_saida).where(Saida.codigo == codigo).limit(1))
        if not existe:
            return codigo


def _servico_text_expr(expr):
    """Normaliza expressão SQL de serviço para comparações semânticas."""
    return func.coalesce(func.unaccent(func.lower(expr)), "")


def _servico_is_shopee_expr(expr):
    return _servico_text_expr(expr).like("%shopee%")


def _servico_is_mercado_expr(expr):
    srv = _servico_text_expr(expr)
    return srv.like("%mercado%") | srv.like("%flex%") | srv.like("%ml%")


def _norm_text(value: Optional[str]) -> str:
    return unicodedata.normalize("NFD", (value or "").strip().lower()).encode("ascii", "ignore").decode("ascii")


def _parse_multi_values(values: Optional[List[str]]) -> List[str]:
    out: List[str] = []
    for raw in values or []:
        if raw is None:
            continue
        for part in str(raw).split(","):
            token = part.strip()
            if token:
                out.append(token)
    return out


def _chunked_ids(values: List[int], chunk_size: int = MAX_IDS_POR_LOTE) -> List[List[int]]:
    if chunk_size <= 0:
        raise ValueError("chunk_size deve ser maior que zero")
    return [values[i : i + chunk_size] for i in range(0, len(values), chunk_size)]


def _status_group_aliases(token: str) -> List[str]:
    key = _norm_text(token).replace("_", " ").replace("-", " ")
    key = " ".join(key.split())
    groups = {
        "saiu": ["saiu", "saiu para entrega", "saiu pra entrega", "saiu_pra_entrega", "saiu_para_entrega"],
        "saiu para entrega": ["saiu", "saiu para entrega", "saiu pra entrega", "saiu_pra_entrega", "saiu_para_entrega"],
        "em rota": ["em rota", "em_rota"],
        "entregue": ["entregue"],
        "ausente": ["ausente"],
        "coletado": ["coletado"],
        "nao coletado": ["nao coletado", "não coletado"],
        "cancelado": ["cancelado", "cancelados"],
        "na base": ["na base", "na_base"],
        "etiquetado": ["etiquetado"],
        "etiqueta gerada": ["etiquetado"],
        "enviado para base": ["enviado_para_base", "enviado para base", "ENVIADO_PARA_BASE"],
        "enviado para a base": ["enviado_para_base", "enviado para a base"],
    }
    normalized = list(groups.get(key, [key]))
    out: set[str] = set()
    for v in normalized:
        v_norm = " ".join(_norm_text(v).replace("_", " ").replace("-", " ").split())
        if not v_norm:
            continue
        out.add(v_norm)
        out.add(v_norm.replace(" ", "_"))
    return sorted(out)


def _acao_equivalente(evento_norm: str) -> str:
    return resolver_chave_acao(evento_norm) or ""


def _nome_base_repasse(db: Session, repasse_base_id: Optional[int]) -> Optional[str]:
    from base_parceira_service import nome_base_repasse

    return nome_base_repasse(db, repasse_base_id)


def _nome_executor_atual(db: Session, saida: Saida) -> Optional[str]:
    """Resolve nome exibível do responsável atual: motoboy ou base que entrega."""
    mid = getattr(saida, "motoboy_id", None)
    if mid is not None:
        motoboy = db.get(Motoboy, mid)
        if motoboy:
            return _get_motoboy_nome(db, motoboy)
    rid = getattr(saida, "repasse_base_id", None)
    if rid is not None:
        return _nome_base_repasse(db, int(rid))
    return getattr(saida, "entregador", None)


def _validar_destino_exclusivo(
    motoboy_id: Optional[int],
    repasse_base_id: Optional[int],
    id_vinculo_sub_base: Optional[int] = None,
) -> None:
    destinos = sum(
        1
        for v in (motoboy_id, repasse_base_id, id_vinculo_sub_base)
        if v is not None
    )
    if destinos > 1:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "DESTINO_AMBIGUO",
                "message": "Informe motoboy, base que entrega ou sub-base, não mais de um destino.",
            },
        )


def _exigir_staff_para_repasse(role: Any) -> None:
    try:
        role_int = int(role)
    except (TypeError, ValueError):
        role_int = -1
    if role_int not in (0, 1, 2):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "REPASSE_SOMENTE_STAFF",
                "message": "Apenas a operação pode enviar pedidos para uma base.",
            },
        )


def _resolve_base_repasse(db: Session, sub_base: str, owner: Optional[Owner], repasse_base_id: int) -> BasePreco:
    from base_parceira_service import validar_destino_repasse

    base = db.get(BasePreco, int(repasse_base_id))
    erro = validar_destino_repasse(db, owner=owner, base=base, sub_base=sub_base)
    if erro:
        raise HTTPException(
            status_code=422,
            detail={"code": "BASE_REPASSE_INVALIDA", "message": erro},
        )
    return base


# ============================================================
# POST — REGISTRAR SAÍDA
# ============================================================

@router.post("/registrar", status_code=201)
def registrar_saida(
    payload: SaidaCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # Dados vindos do JWT
    sub_base = current_user.sub_base
    username = current_user.username
    ignorar_coleta = bool(current_user.ignorar_coleta)
    owner_valor = Decimal(getattr(current_user, "owner_valor", 0))

    if not sub_base or not username:
        raise HTTPException(401, "Usuário inválido.")

    # Resolver entregador (obrigatório): prioriza entregador_id, depois nome
    entregador_id, entregador_nome = _resolve_entregador(
        db, sub_base,
        entregador_id=payload.entregador_id,
        entregador_nome=payload.entregador,
    )

    # Normalização
    codigo = payload.codigo.strip()
    servico = canonicalize_servico(payload.servico)
    status_val = normalizar_status_saida(payload.status)

    # Duplicidade
    existente = db.scalar(
        select(Saida.id_saida).where(
            Saida.sub_base == sub_base,
            Saida.codigo == codigo
        )
    )
    if existente:
        raise HTTPException(
            409,
            {"code": "DUPLICATE_SAIDA", "message": f"Código '{codigo}' já registrado."}
        )

    # Coleta obrigatória
    if not ignorar_coleta:
        coleta_exists = db.scalar(
            select(Coleta.id_coleta).where(
                Coleta.sub_base == sub_base,
                Coleta.username_entregador == entregador_nome
            )
        )
        if not coleta_exists:
            raise HTTPException(
                409,
                {"code": "COLETA_OBRIGATORIA", "message": "Este cliente exige coleta antes da saída."}
            )

    qr_raw = getattr(payload, "qr_payload_raw", None)
    store_qr = _should_store_qr_payload_raw(servico, qr_raw)

    from hub_ownership import checar_propriedade_bipagem, raise_pacote_indisponivel

    bloqueio_hub = checar_propriedade_bipagem(
        db,
        sub_base=sub_base,
        codigo=codigo,
        qr_payload_raw=qr_raw,
        saida_local=None,
    )
    if bloqueio_hub is not None:
        raise_pacote_indisponivel()

    from hub_copia import STATUS_RECEBIDO_TRANSPORTADORA, garantir_copia_leitura

    copiada = garantir_copia_leitura(
        db,
        sub_base=sub_base,
        codigo=codigo,
        saida_local=None,
        status_inicial=STATUS_RECEBIDO_TRANSPORTADORA,
        username=username,
        user_id=getattr(current_user, "id", None),
        qr_payload_raw=qr_raw,
    )
    if copiada is not None:
        st_copia = normalizar_status_saida(copiada.status)
        if st_copia != STATUS_RECEBIDO_TRANSPORTADORA:
            raise HTTPException(
                409,
                {"code": "DUPLICATE_SAIDA", "message": f"Código '{codigo}' já registrado."},
            )
        copiada.status = status_val
        copiada.entregador = entregador_nome
        copiada.entregador_id = entregador_id
        db.add(
            SaidaHistorico(
                id_saida=copiada.id_saida,
                evento="lido",
                status_anterior=STATUS_RECEBIDO_TRANSPORTADORA,
                status_novo=status_val,
                user_id=getattr(current_user, "id", None),
            )
        )
        if ignorar_coleta and status_val == "saiu":
            db.add(
                OwnerCobrancaItem(
                    sub_base=sub_base,
                    id_coleta=None,
                    id_saida=copiada.id_saida,
                    valor=owner_valor,
                )
            )
        try:
            db.commit()
            db.refresh(copiada)
        except Exception as e:
            db.rollback()
            raise HTTPException(500, f"Erro ao registrar saída: {e}")
        return SaidaOut.model_validate(copiada)

    try:
        row = Saida(
            sub_base=sub_base,
            username=username,
            entregador=entregador_nome,
            entregador_id=entregador_id,
            codigo=codigo,
            servico=servico,
            status=status_val,
            qr_payload_raw=qr_raw.strip() if store_qr and qr_raw else None,
        )
        db.add(row)
        db.flush()

        # ignorar_coleta: cobrança apenas para status "saiu" (cancelado e outros não cobram)
        if ignorar_coleta and status_val == "saiu":
            db.add(
                OwnerCobrancaItem(
                    sub_base=sub_base,
                    id_coleta=None,
                    id_saida=row.id_saida,
                    valor=owner_valor,
                )
            )

        db.commit()
        db.refresh(row)

    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(500, f"Erro ao registrar saída: {e}")

    return SaidaOut.model_validate(row)


# ============================================================
# POST — LER SAÍDA (fluxo unificado: 1 SELECT + 1 INSERT ou UPDATE)
# ============================================================
# Performance: evita GET listar?codigo= pesado; um único request decide e persiste.
# Idempotência: mesmo código + mesmo entregador → 200 com dados existentes (409 só para TROCA_ENTREGADOR).
@router.post("/ler")
def ler_saida(
    payload: SaidaLerIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    sub_base = current_user.sub_base
    username = current_user.username
    role = getattr(current_user, "role", None)
    ignorar_coleta = bool(current_user.ignorar_coleta)
    entrada_obrigatoria = bool(getattr(current_user, "entrada_obrigatoria_habilitada", False))
    owner_valor = Decimal(getattr(current_user, "owner_valor", 0))

    if not sub_base or not username:
        raise HTTPException(401, "Usuário inválido.")

    owner_row = db.scalar(select(Owner).where(Owner.sub_base == sub_base))
    bloquear_saida_sem_coleta = False
    exigir_coleta_antes_da_entrada = False
    fluxo_sessoes = False
    if owner_row is not None:
        ignorar_coleta = bool(owner_row.ignorar_coleta)
        entrada_obrigatoria = bool(getattr(owner_row, "entrada_obrigatoria_habilitada", False))
        bloquear_saida_sem_coleta = bool(getattr(owner_row, "bloquear_saida_sem_coleta", False))
        exigir_coleta_antes_da_entrada = bool(
            getattr(owner_row, "exigir_coleta_antes_da_entrada", False)
        )
    coleta_habilitada = not ignorar_coleta
    entrada_habilitada = entrada_obrigatoria

    origem_leitura = ensure_manual_code_entry_allowed(
        db,
        current_user,
        origem=getattr(payload, "origem", None) or "manual",
    )
    logger.info(
        "ler_saida origem=%s user_id=%s role=%s",
        origem_leitura,
        getattr(current_user, "id", None),
        role,
    )

    motoboy_id: Optional[int] = None
    entregador_id: Optional[int] = None
    entregador_nome: str = ""
    vinculo_transferencia = None
    repasse_base_id: Optional[int] = None
    base_repasse = None

    _validar_destino_exclusivo(
        payload.motoboy_id, payload.repasse_base_id, payload.id_vinculo_sub_base
    )

    if payload.id_vinculo_sub_base is not None:
        from hub_copia import regra_dois_owners_ativa, vinculo_ativo_da_origem

        if not regra_dois_owners_ativa():
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "TRANSFERENCIA_INDISPONIVEL",
                    "message": "A transferência para sub-base ainda não está ativa nesta operação.",
                },
            )
        vinculo_transferencia = vinculo_ativo_da_origem(db, sub_base, int(payload.id_vinculo_sub_base))
        if vinculo_transferencia is None:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "SUB_BASE_SEM_VINCULO",
                    "message": "Vincule a sub-base a outra operação ROTEVO antes de enviar o pacote.",
                },
            )
        entregador_nome = (vinculo_transferencia.nome or "Sub-base").strip()
    elif payload.repasse_base_id is not None:
        _exigir_staff_para_repasse(role)
        base_repasse = _resolve_base_repasse(
            db, sub_base, owner_row, int(payload.repasse_base_id)
        )
        repasse_base_id = int(base_repasse.id_base)
        entregador_nome = ""
    elif payload.motoboy_id is not None:
        motoboy = _resolve_motoboy_for_subbase(db, sub_base, payload.motoboy_id)
        motoboy_id = motoboy.id_motoboy
        entregador_nome = _get_motoboy_nome(db, motoboy)
    elif payload.entregador_id is not None or (payload.entregador and payload.entregador.strip()):
        entregador_id, entregador_nome = _resolve_entregador(
            db, sub_base,
            entregador_id=payload.entregador_id,
            entregador_nome=payload.entregador,
        )
    else:
        raise HTTPException(
            status_code=422,
            detail={"code": "ENTREGADOR_OBRIGATORIO", "message": "Informe motoboy_id, base que entrega ou entregador."},
        )

    # motoboy_id só é conhecido após resolver o destinatário.
    fluxo_sessoes_owner = bool(
        motoboy_id is not None
        and owner_row is not None
        and getattr(owner_row, "confirmacao_saida_sessoes_habilitada", False)
    )
    # Flag on: staff e motoboy bipam em AGUARDANDO + sessão; atribuição/push no Finalizar.
    # Flag off: legado SAIU_PARA_ENTREGA imediato (staff e motoboy).
    fluxo_sessoes = (
        bool(fluxo_sessoes_owner)
        and vinculo_transferencia is None
        and repasse_base_id is None
    )
    status_saida_lida = (
        "ENVIADO_SUB_BASE"
        if vinculo_transferencia is not None
        else STATUS_ENVIADO_PARA_BASE
        if repasse_base_id is not None
        else STATUS_AGUARDANDO_CONFIRMACAO_SAIDA
        if fluxo_sessoes
        else STATUS_SAIU_PARA_ENTREGA
    )

    def _status_final_leitura() -> str:
        if vinculo_transferencia is not None:
            return "ENVIADO_SUB_BASE"
        if repasse_base_id is not None:
            return STATUS_ENVIADO_PARA_BASE
        return status_saida_lida if motoboy_id else "saiu"

    def _evento_leitura() -> str:
        if repasse_base_id is not None:
            return "enviado_para_base"
        return "leitura_saida" if fluxo_sessoes else "lido"

    def _payload_leitura() -> Optional[str]:
        if repasse_base_id is None:
            return None
        return json.dumps(
            {
                "repasse_base_id": repasse_base_id,
                "base": _nome_base_repasse(db, repasse_base_id),
            },
            ensure_ascii=False,
        )

    def _aplicar_destino(row: Saida) -> None:
        if repasse_base_id is not None:
            row.repasse_base_id = repasse_base_id
            row.motoboy_id = None
            row.entregador_id = None
            row.entregador = None
        else:
            row.repasse_base_id = None

    def _mesmo_destino_leitura(row: Saida) -> bool:
        if repasse_base_id is not None:
            return getattr(row, "repasse_base_id", None) == repasse_base_id
        if getattr(row, "repasse_base_id", None) is not None:
            return False
        mesmo = False
        if motoboy_id is not None:
            mesmo = row.motoboy_id == motoboy_id
        if not mesmo and entregador_id is not None:
            mesmo = row.entregador_id == entregador_id
        if not mesmo:
            mesmo = _normalizar_nome(entregador_nome or "") == _normalizar_nome(row.entregador or "")
        return mesmo

    def _exigir_transferencia(row: Saida) -> None:
        if vinculo_transferencia is None:
            return
        if str(getattr(row, "status", "") or "").strip().upper() != "ENVIADO_SUB_BASE":
            return
        from hub_copia import transferir_para_sub_base

        dest = transferir_para_sub_base(
            db,
            saida_origem=row,
            vinculo=vinculo_transferencia,
            user_id=getattr(current_user, "id", None),
        )
        if dest is None:
            db.rollback()
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "TRANSFERENCIA_NAO_REALIZADA",
                    "message": "Não foi possível enviar o pacote à sub-base. Confira o código completo, o vínculo e a cobertura de CEP.",
                },
            )

    def _commit_leitura(row: Saida) -> None:
        _exigir_transferencia(row)
        db.commit()
        db.refresh(row)

    def _vincular_sessao(row: Saida):
        if not fluxo_sessoes or motoboy_id is None:
            return None
        from saida_sessao_service import incluir_saida_na_sessao

        row.status = STATUS_AGUARDANDO_CONFIRMACAO_SAIDA
        return incluir_saida_na_sessao(
            db,
            saida=row,
            sub_base=sub_base,
            motoboy_id=int(motoboy_id),
            user_id=getattr(current_user, "id", None),
            flag_ja_validada=True,
        )

    def _resposta_leitura(row: Saida, qr_result, sessao=None) -> dict:
        from saida_operacional_pure import rotulo_situacao

        out = _saida_out_com_qr(row, qr_result)
        from saida_sessao_service import campos_sessao_leitura

        out.update(
            {
                "fluxo_confirmacao_ativo": fluxo_sessoes_owner,
                "situacao": row.status,
                "situacao_label": rotulo_situacao(row.status),
                "repasse_base_id": getattr(row, "repasse_base_id", None),
                "repasse_base_nome": _nome_base_repasse(db, getattr(row, "repasse_base_id", None)),
                **campos_sessao_leitura(db, sessao),
            }
        )
        return out

    codigo_norm, servico_norm, qr_from_norm = normalize_codigo(payload.codigo.strip(), strict_qr=False)
    if codigo_norm is None or servico_norm is None:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "CODIGO_INVALIDO",
                "message": "Código inválido. Use etiqueta Shopee, Mercado Livre, telefone válido ou AVULSO-*.",
            },
        )
    codigo = codigo_norm
    servico = canonicalize_servico(servico_norm)
    qr_payload_raw = payload.qr_payload_raw
    if qr_from_norm and not qr_payload_raw:
        qr_payload_raw = qr_from_norm

    # 1 SELECT por (sub_base, codigo) — índice existente, O(1)
    existente = db.scalar(
        select(Saida).where(
            Saida.sub_base == sub_base,
            Saida.codigo == codigo,
        )
    )

    from hub_ownership import checar_propriedade_bipagem

    bloqueio_hub = checar_propriedade_bipagem(
        db,
        sub_base=sub_base,
        codigo=codigo,
        qr_payload_raw=qr_payload_raw,
        saida_local=existente,
    )
    if bloqueio_hub is not None:
        return bloqueio_hub

    from hub_copia import STATUS_RECEBIDO_TRANSPORTADORA, garantir_copia_leitura

    existente = garantir_copia_leitura(
        db,
        sub_base=sub_base,
        codigo=codigo,
        saida_local=existente,
        status_inicial=STATUS_RECEBIDO_TRANSPORTADORA,
        username=username,
        user_id=getattr(current_user, "id", None),
        qr_payload_raw=qr_payload_raw,
    )

    if existente is None:
        raise_if_selecao_sem_registro(origem_leitura)
        from envio_proprio_service import admitir_envio_proprio_no_tenant, get_envio_by_codigo_global, is_codigo_rte

        # RTE: se políticas exigem coleta/entrada, não materializa na saída — só informa pré-requisito.
        if is_codigo_rte(codigo) and get_envio_by_codigo_global(db, codigo) is not None:
            if coleta_habilitada or entrada_habilitada:
                gate = avaliar_prerequisito_saida(
                    coleta_habilitada=coleta_habilitada,
                    entrada_habilitada=entrada_habilitada,
                    saida_existe=False,
                    status_norm="ETIQUETADO",
                    permitir_registrar_nao_coletado=False,
                    exigir_coleta_antes_da_entrada=exigir_coleta_antes_da_entrada,
                )
                if gate:
                    return JSONResponse(status_code=422, content=gate)
            # Modo saída direta: materializa localmente e segue
            admitida = admitir_envio_proprio_no_tenant(
                db,
                sub_base=sub_base,
                codigo=codigo,
                status_inicial=_status_final_leitura(),
                username=username,
                user_id=getattr(current_user, "id", None),
                evento_historico=_evento_leitura(),
            )
            if admitida is not None:
                admitida.entregador = entregador_nome
                admitida.entregador_id = entregador_id
                admitida.motoboy_id = motoboy_id
                _aplicar_destino(admitida)
                sessao = _vincular_sessao(admitida)
                db.add(
                    OwnerCobrancaItem(
                        sub_base=sub_base,
                        id_coleta=None,
                        id_saida=admitida.id_saida,
                        valor=owner_valor,
                    )
                )
                try:
                    _commit_leitura(admitida)
                except HTTPException:
                    db.rollback()
                    raise
                except Exception as e:
                    db.rollback()
                    raise HTTPException(500, f"Erro ao registrar saída: {e}")
                # Push fora do try da gravação: falha de push não mascara sucesso.
                # Sessão AGUARDANDO só notifica no Finalizar.
                _enqueue_atribuicao_push_externa(
                    db,
                    current_user=current_user,
                    sub_base=sub_base,
                    motoboy_id=motoboy_id,
                    codigo=codigo,
                    saida=admitida,
                )
                return JSONResponse(
                    status_code=201,
                    content=_resposta_leitura(admitida, None, sessao),
                )

        permitir_soft = bool(payload.registrar_nao_coletado) and not bloquear_saida_sem_coleta
        gate = avaliar_prerequisito_saida(
            coleta_habilitada=coleta_habilitada,
            entrada_habilitada=entrada_habilitada,
            saida_existe=False,
            permitir_registrar_nao_coletado=permitir_soft,
            exigir_coleta_antes_da_entrada=exigir_coleta_antes_da_entrada,
        )
        if gate:
            return JSONResponse(status_code=422, content=gate)
        # status: "saiu" quando sem coleta; "não coletado" quando usuário confirmou registrar mesmo assim.
        # Destino da base que entrega permanece ENVIADO_PARA_BASE, inclusive no registro excepcional.
        status_inicial = (
            _status_final_leitura()
            if repasse_base_id is not None
            else ("não coletado" if permitir_soft else _status_final_leitura())
        )
        store_qr = _should_store_qr_payload_raw(servico, qr_payload_raw)
        try:
            row = Saida(
                sub_base=sub_base,
                username=username,
                entregador=entregador_nome,
                entregador_id=entregador_id,
                motoboy_id=motoboy_id,
                codigo=codigo,
                servico=servico,
                status=status_inicial,
                qr_payload_raw=qr_payload_raw.strip() if store_qr and qr_payload_raw else None,
                repasse_base_id=repasse_base_id,
            )
            _aplicar_destino(row)
            db.add(row)
            db.flush()
            db.add(
                SaidaHistorico(
                    id_saida=row.id_saida,
                    evento=_evento_leitura(),
                    status_novo=status_inicial,
                    user_id=getattr(current_user, "id", None),
                    payload=_payload_leitura(),
                )
            )
            db.add(
                OwnerCobrancaItem(
                    sub_base=sub_base,
                    id_coleta=None,
                    id_saida=row.id_saida,
                    valor=owner_valor,
                )
            )
            qr_result = apply_qr_payload_if_needed(row, None, servico)
            sessao = _vincular_sessao(row)
            _commit_leitura(row)
        except HTTPException:
            db.rollback()
            raise
        except Exception as e:
            db.rollback()
            raise HTTPException(500, f"Erro ao registrar saída: {e}")
        # Push depois do commit: falha não vira 500 da leitura.
        _enqueue_atribuicao_push_externa(
            db,
            current_user=current_user,
            sub_base=sub_base,
            motoboy_id=motoboy_id,
            codigo=codigo,
            saida=row,
        )
        return JSONResponse(
            status_code=201,
            content=_resposta_leitura(row, qr_result, sessao),
        )

    # Existe: decidir por status e entregador
    status_norm = normalizar_status_saida(existente.status)

    if status_norm == "ENVIADO_SUB_BASE":
        if vinculo_transferencia is None:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "JA_ENVIADO_SUB_BASE",
                    "message": "Este pacote já foi enviado à sub-base.",
                },
            )
        try:
            _commit_leitura(existente)
        except HTTPException:
            raise
        except Exception:
            db.rollback()
            raise HTTPException(500, "Erro ao transferir o pacote para a sub-base.")
        return _resposta_leitura(existente, apply_qr_payload_if_needed(existente, qr_payload_raw, servico), None)

    if status_norm == "ETIQUETADO":
        gate = avaliar_prerequisito_saida(
            coleta_habilitada=coleta_habilitada,
            entrada_habilitada=entrada_habilitada,
            saida_existe=True,
            status_norm=status_norm,
            exigir_coleta_antes_da_entrada=exigir_coleta_antes_da_entrada,
        )
        if gate:
            return JSONResponse(status_code=422, content=gate)
        # Sem pré-requisito: promove etiqueta → saiu
        status_anterior = existente.status
        existente.status = _status_final_leitura()
        existente.entregador_id = entregador_id
        existente.entregador = entregador_nome
        if motoboy_id is not None:
            existente.motoboy_id = motoboy_id
        _aplicar_destino(existente)
        qr_result = apply_qr_payload_if_needed(existente, qr_payload_raw, servico)
        sessao = _vincular_sessao(existente)
        db.add(
            SaidaHistorico(
                id_saida=existente.id_saida,
                evento=_evento_leitura(),
                status_anterior=status_anterior,
                status_novo=existente.status,
                user_id=getattr(current_user, "id", None),
                payload=_payload_leitura(),
            )
        )
        db.add(
            OwnerCobrancaItem(
                sub_base=sub_base,
                id_coleta=None,
                id_saida=existente.id_saida,
                valor=owner_valor,
            )
        )
        try:
            _commit_leitura(existente)
        except HTTPException:
            db.rollback()
            raise
        except Exception:
            db.rollback()
            raise HTTPException(500, "Erro ao atualizar saída.")
        _enqueue_atribuicao_push_externa(
            db,
            current_user=current_user,
            sub_base=sub_base,
            motoboy_id=motoboy_id,
            codigo=existente.codigo,
            saida=existente,
        )
        return _resposta_leitura(existente, qr_result, sessao)

    if status_norm == "aguardando_coleta":
        from hub_flex import flex_aplicavel, registrar_coleta_implicita

        if not flex_aplicavel(existente):
            # Pedido sincronizado (ML/Shopee) só vira Coletado pela coleta, que registra a cobrança.
            return JSONResponse(
                status_code=422,
                content={
                    "code": "AGUARDANDO_COLETA",
                    "message": "Este pedido ainda não foi coletado. Registre a coleta na tela de Coleta antes da saída.",
                },
            )
        status_anterior = existente.status
        existente.status = _status_final_leitura()
        existente.entregador_id = entregador_id
        existente.entregador = entregador_nome
        if motoboy_id is not None:
            existente.motoboy_id = motoboy_id
        _aplicar_destino(existente)
        qr_result = apply_qr_payload_if_needed(existente, qr_payload_raw, servico)
        sessao = _vincular_sessao(existente)
        registrar_coleta_implicita(
            db,
            existente,
            origem="saida",
            user_id=getattr(current_user, "id", None),
            status_anterior=status_anterior,
        )
        db.add(
            SaidaHistorico(
                id_saida=existente.id_saida,
                evento=_evento_leitura(),
                status_anterior=status_anterior,
                status_novo=existente.status,
                user_id=getattr(current_user, "id", None),
                payload=_payload_leitura(),
            )
        )
        try:
            _commit_leitura(existente)
        except HTTPException:
            db.rollback()
            raise
        except Exception:
            db.rollback()
            raise HTTPException(500, "Erro ao atualizar saída.")
        _enqueue_atribuicao_push_externa(
            db,
            current_user=current_user,
            sub_base=sub_base,
            motoboy_id=motoboy_id,
            codigo=existente.codigo,
            saida=existente,
        )
        return _resposta_leitura(existente, qr_result, sessao)

    if status_norm == "coletado" or status_norm == "RECEBIDO_TRANSPORTADORA":
        from hub_flex import flex_aplicavel

        gate = avaliar_prerequisito_saida(
            coleta_habilitada=coleta_habilitada,
            entrada_habilitada=entrada_habilitada,
            saida_existe=True,
            status_norm=status_norm,
            exigir_coleta_antes_da_entrada=exigir_coleta_antes_da_entrada,
            pacote_integrado_flex=flex_aplicavel(existente),
        )
        if gate:
            return JSONResponse(status_code=422, content=gate)
        # coletado → UPDATE para saiu / SAIU_PARA_ENTREGA
        status_anterior = existente.status
        existente.status = _status_final_leitura()
        existente.entregador_id = entregador_id
        existente.entregador = entregador_nome
        if motoboy_id is not None:
            existente.motoboy_id = motoboy_id
        _aplicar_destino(existente)
        qr_result = apply_qr_payload_if_needed(existente, qr_payload_raw, servico)
        sessao = _vincular_sessao(existente)
        db.add(
            SaidaHistorico(
                id_saida=existente.id_saida,
                evento=_evento_leitura(),
                status_anterior=status_anterior,
                status_novo=existente.status,
                user_id=getattr(current_user, "id", None),
                payload=_payload_leitura(),
            )
        )
        try:
            _commit_leitura(existente)
        except HTTPException:
            db.rollback()
            raise
        except Exception:
            db.rollback()
            raise HTTPException(500, "Erro ao atualizar saída.")
        _enqueue_atribuicao_push_externa(
            db,
            current_user=current_user,
            sub_base=sub_base,
            motoboy_id=motoboy_id,
            codigo=existente.codigo,
            saida=existente,
        )
        return _resposta_leitura(existente, qr_result, sessao)

    if status_norm == STATUS_NA_BASE:
        status_anterior = existente.status
        existente.status = _status_final_leitura()
        existente.entregador_id = entregador_id
        existente.entregador = entregador_nome
        if motoboy_id is not None:
            existente.motoboy_id = motoboy_id
        _aplicar_destino(existente)
        qr_result = apply_qr_payload_if_needed(existente, qr_payload_raw, servico)
        sessao = _vincular_sessao(existente)
        db.add(
            SaidaHistorico(
                id_saida=existente.id_saida,
                evento=_evento_leitura(),
                status_anterior=status_anterior,
                status_novo=existente.status,
                user_id=getattr(current_user, "id", None),
                payload=_payload_leitura(),
            )
        )
        try:
            _commit_leitura(existente)
        except HTTPException:
            db.rollback()
            raise
        except Exception:
            db.rollback()
            raise HTTPException(500, "Erro ao atualizar saída.")
        _enqueue_atribuicao_push_externa(
            db,
            current_user=current_user,
            sub_base=sub_base,
            motoboy_id=motoboy_id,
            codigo=existente.codigo,
            saida=existente,
        )
        return _resposta_leitura(existente, qr_result, sessao)

    if not _status_ja_em_rota_ou_saida(status_norm):
        from hub_flex import flex_aplicavel

        gate = avaliar_prerequisito_saida(
            coleta_habilitada=coleta_habilitada,
            entrada_habilitada=entrada_habilitada,
            saida_existe=True,
            status_norm=status_norm,
            ja_em_rota_ou_saida=False,
            exigir_coleta_antes_da_entrada=exigir_coleta_antes_da_entrada,
            pacote_integrado_flex=flex_aplicavel(existente),
        )
        if gate:
            return JSONResponse(status_code=422, content=gate)

    if _status_ja_em_rota_ou_saida(status_norm):
        # Pacote removido da sessão fica aguardando, sem motoboy. A leitura seguinte
        # reabre vínculo na sessão atual e não é troca de entregador.
        if (
            fluxo_sessoes
            and motoboy_id is not None
            and status_norm == STATUS_AGUARDANDO_CONFIRMACAO_SAIDA
            and existente.motoboy_id is None
        ):
            status_anterior = existente.status
            existente.status = STATUS_AGUARDANDO_CONFIRMACAO_SAIDA
            existente.motoboy_id = motoboy_id
            existente.entregador_id = entregador_id
            existente.entregador = entregador_nome
            qr_result = apply_qr_payload_if_needed(existente, qr_payload_raw, servico)
            sessao = _vincular_sessao(existente)
            db.add(
                SaidaHistorico(
                    id_saida=existente.id_saida,
                    evento="leitura_saida",
                    status_anterior=status_anterior,
                    status_novo=existente.status,
                    motoboy_id_anterior=None,
                    motoboy_id_novo=motoboy_id,
                    user_id=getattr(current_user, "id", None),
                )
            )
            try:
                _commit_leitura(existente)
            except HTTPException:
                db.rollback()
                raise
            except Exception:
                db.rollback()
                raise HTTPException(500, "Erro ao reatribuir saída.")
            return _resposta_leitura(existente, qr_result, sessao)

        # mesmo entregador/motoboy/base → 200 idempotente (sem 409)
        mesmo_ent = _mesmo_destino_leitura(existente)
        if mesmo_ent:
            if _status_esta_finalizado(status_norm):
                registrar_log_leitura_critico(
                    sub_base=sub_base,
                    username=username,
                    origem="desconhecida",
                    tipo="saida",
                    codigo=existente.codigo,
                    resultado="bloqueio_status_finalizado",
                    role=role,
                    motoboy_id=motoboy_id,
                    id_saida=existente.id_saida,
                    origem_app="web",
                    endpoint="/saidas/ler",
                )
                return JSONResponse(
                    status_code=422,
                    content={
                        "code": "STATUS_FINALIZADO",
                        "id_saida": existente.id_saida,
                        "status_atual": status_norm,
                        "message": f"Pedido com status finalizado: {status_norm}.",
                        "entregador_atual": existente.entregador,
                    },
                )
            ctx_map = carregar_contexto_operacional(db, [existente.id_saida])
            data_operacional = _ctx_data_operacional(existente, ctx_map)
            hoje = _hoje_operacional()
            if data_operacional < hoje:
                registrar_log_leitura_critico(
                    sub_base=sub_base,
                    username=username,
                    origem="desconhecida",
                    tipo="saida",
                    codigo=existente.codigo,
                    resultado="leitura_dia_anterior_aguardando_confirmacao",
                    role=role,
                    motoboy_id=motoboy_id,
                    id_saida=existente.id_saida,
                    origem_app="web",
                    endpoint="/saidas/ler",
                )
                nome_destino = _nome_executor_atual(db, existente) or existente.entregador
                return JSONResponse(
                    status_code=409,
                    content={
                        "code": "LEITURA_DIA_ANTERIOR",
                        "id_saida": existente.id_saida,
                        "data_operacional_anterior": data_operacional.isoformat(),
                        "status_atual": existente.status,
                        "motoboy_id": existente.motoboy_id,
                        "repasse_base_id": getattr(existente, "repasse_base_id", None),
                        "motoboy_nome": nome_destino,
                        "message": (
                            "Pedido já lido em data anterior para a mesma base."
                            if getattr(existente, "repasse_base_id", None) is not None
                            else "Pedido já lido em data anterior para o mesmo motoboy."
                        ),
                    },
                )
            qr_result = apply_qr_payload_if_needed(existente, qr_payload_raw, servico)
            sessao = None
            incluiu_sessao = False
            if fluxo_sessoes and motoboy_id is not None:
                from saida_sessao_service import localizar_sessao_do_item

                sessao = localizar_sessao_do_item(
                    db,
                    id_saida=int(existente.id_saida),
                    sub_base=sub_base,
                    motoboy_id=int(motoboy_id),
                )
                if (
                    sessao is None
                    and status_norm == STATUS_AGUARDANDO_CONFIRMACAO_SAIDA
                ):
                    sessao = _vincular_sessao(existente)
                    incluiu_sessao = sessao is not None
            if qr_result.get("updated") or incluiu_sessao:
                try:
                    _commit_leitura(existente)
                except HTTPException:
                    db.rollback()
                    raise
                except Exception:
                    db.rollback()
                    raise HTTPException(500, "Erro ao atualizar QR da saída.")
            registrar_log_leitura_critico(
                sub_base=sub_base,
                username=username,
                origem="desconhecida",
                tipo="saida",
                codigo=existente.codigo,
                resultado="duplicado",
                role=role,
                motoboy_id=motoboy_id,
                id_saida=existente.id_saida,
                origem_app="web",
                endpoint="/saidas/ler",
            )
            return _resposta_leitura(existente, qr_result, sessao)
        # outro entregador → 409 para front acionar PATCH de troca.
        # Sem retry: front trata com Swal + PATCH, evita latência de retry em fluxo normal.
        registrar_log_leitura_critico(
            sub_base=sub_base,
            username=username,
            origem="desconhecida",
            tipo="saida",
            codigo=existente.codigo,
            resultado="atribuido_a_outro",
            role=role,
            motoboy_id=motoboy_id,
            id_saida=existente.id_saida,
            origem_app="web",
            endpoint="/saidas/ler",
        )
        troca_payload = {
            "code": "TROCA_ENTREGADOR",
            "id_saida": existente.id_saida,
            "message": "Código já saiu com outro entregador.",
            "entregador_atual": _nome_executor_atual(db, existente) or existente.entregador,
            "username": existente.username,
            "status_atual": status_norm,
        }
        return JSONResponse(status_code=409, content=troca_payload)

    if status_norm == STATUS_ENTREGUE:
        mesmo_ent = _mesmo_destino_leitura(existente)
        if not mesmo_ent:
            registrar_log_leitura_critico(
                sub_base=sub_base,
                username=username,
                origem="desconhecida",
                tipo="saida",
                codigo=existente.codigo,
                resultado="atribuido_a_outro",
                role=role,
                motoboy_id=motoboy_id,
                id_saida=existente.id_saida,
                origem_app="web",
                endpoint="/saidas/ler",
            )
            return JSONResponse(
                status_code=409,
                content={
                    "code": "TROCA_ENTREGADOR",
                    "id_saida": existente.id_saida,
                    "message": "Pedido entregue com outro entregador.",
                    "entregador_atual": existente.entregador,
                    "username": existente.username,
                    "status_atual": status_norm,
                },
            )
        registrar_log_leitura_critico(
            sub_base=sub_base,
            username=username,
            origem="desconhecida",
            tipo="saida",
            codigo=existente.codigo,
            resultado="bloqueio_status_finalizado",
            role=role,
            motoboy_id=motoboy_id,
            id_saida=existente.id_saida,
            origem_app="web",
            endpoint="/saidas/ler",
        )
        return JSONResponse(
            status_code=422,
            content=_status_finalizado_detail(existente, status_norm),
        )

    if _status_esta_finalizado(status_norm):
        registrar_log_leitura_critico(
            sub_base=sub_base,
            username=username,
            origem="desconhecida",
            tipo="saida",
            codigo=existente.codigo,
            resultado="bloqueio_status_finalizado",
            role=role,
            motoboy_id=motoboy_id,
            id_saida=existente.id_saida,
            origem_app="web",
            endpoint="/saidas/ler",
        )
        return JSONResponse(
            status_code=422,
            content={
                "code": "STATUS_FINALIZADO",
                "id_saida": existente.id_saida,
                "status_atual": status_norm,
                "message": f"Pedido com status finalizado: {status_norm}.",
                "entregador_atual": existente.entregador,
            },
        )

    if status_norm == STATUS_ENCERRADO_SISTEMA:
        from avulso_campos_service import (
            build_label_amigavel,
            encontrar_pendentes_mesma_identificacao,
            resolve_campos_ativos,
            valores_por_saida,
        )

        pendentes = encontrar_pendentes_mesma_identificacao(
            db, sub_base=sub_base, saida=existente
        )
        if pendentes:
            pend = pendentes[0]
            campos_cfg = resolve_campos_ativos(
                db, sub_base=sub_base, contexto="TODOS_AVULSO"
            )
            label_pend = build_label_amigavel(
                pend.codigo,
                base_legado=pend.base,
                campos_cfg=campos_cfg,
                valores=valores_por_saida(db, int(pend.id_saida)),
            )
            registrar_log_leitura_critico(
                sub_base=sub_base,
                username=username,
                origem="desconhecida",
                tipo="saida",
                codigo=existente.codigo,
                resultado="bloqueio_encerrado_com_pendente",
                role=role,
                motoboy_id=motoboy_id,
                id_saida=existente.id_saida,
                origem_app="web",
                endpoint="/saidas/ler",
            )
            return JSONResponse(
                status_code=409,
                content={
                    "code": "AVULSO_PENDENTE_EXISTENTE",
                    "message": (
                        "Este pedido já foi encerrado. Há um avulso ativo com a mesma "
                        "identificação — use o pedido novo, não o encerrado."
                    ),
                    "id_saida_encerrado": existente.id_saida,
                    "codigo_encerrado": existente.codigo,
                    "id_saida_pendente": pend.id_saida,
                    "codigo_pendente": pend.codigo,
                    "codigo_exibicao_pendente": label_pend,
                    "status_pendente": pend.status,
                },
            )
        status_anterior = existente.status
        existente.status = _status_final_leitura()
        existente.entregador_id = entregador_id
        existente.entregador = entregador_nome
        if motoboy_id is not None:
            existente.motoboy_id = motoboy_id
        _aplicar_destino(existente)
        qr_result = apply_qr_payload_if_needed(existente, qr_payload_raw, servico)
        sessao = _vincular_sessao(existente)
        db.add(
            SaidaHistorico(
                id_saida=existente.id_saida,
                evento="enviado_para_base" if repasse_base_id is not None else "assumir",
                status_anterior=status_anterior,
                status_novo=existente.status,
                motoboy_id_anterior=None,
                motoboy_id_novo=motoboy_id,
                user_id=getattr(current_user, "id", None),
                payload=_payload_leitura() or "reativado_de_encerrado_sistema",
            )
        )
        try:
            _commit_leitura(existente)
        except HTTPException:
            db.rollback()
            raise
        except Exception:
            db.rollback()
            raise HTTPException(500, "Erro ao reativar saída encerrada.")
        return _resposta_leitura(existente, qr_result, sessao)

    # status cancelado ou outro: tenta completar QR; retorna como está
    qr_result = apply_qr_payload_if_needed(existente, qr_payload_raw, servico)
    if qr_result.get("updated"):
        try:
            _commit_leitura(existente)
        except HTTPException:
            db.rollback()
            raise
        except Exception:
            db.rollback()
            raise HTTPException(500, "Erro ao atualizar QR da saída.")
    return _saida_out_com_qr(existente, qr_result)


@router.post("/confirmar-nova-saida-mesmo-entregador")
def confirmar_nova_saida_mesmo_entregador(
    payload: ConfirmarNovaSaidaMesmoEntregadorIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    sub_base = current_user.sub_base
    username = current_user.username
    if not sub_base or not username:
        raise HTTPException(401, "Usuário inválido.")

    saida = db.scalar(
        select(Saida).where(
            Saida.id_saida == payload.id_saida,
            Saida.sub_base == sub_base,
        )
    )
    if saida is None:
        raise HTTPException(404, "Saída não encontrada.")

    status_norm = normalizar_status_saida(saida.status)
    if _status_esta_finalizado(status_norm):
        registrar_log_leitura_critico(
            sub_base=sub_base,
            username=username,
            origem="desconhecida",
            tipo="saida",
            codigo=saida.codigo,
            resultado="bloqueio_status_finalizado",
            role=getattr(current_user, "role", None),
            motoboy_id=saida.motoboy_id,
            id_saida=saida.id_saida,
            origem_app=payload.origem or "web",
            endpoint="/saidas/confirmar-nova-saida-mesmo-entregador",
        )
        return JSONResponse(
            status_code=422,
            content={
                "code": "STATUS_FINALIZADO",
                "id_saida": saida.id_saida,
                "status_atual": status_norm,
                "message": f"Pedido com status finalizado: {status_norm}.",
                "entregador_atual": saida.entregador,
            },
        )

    _validar_destino_exclusivo(payload.motoboy_id, payload.repasse_base_id)
    if payload.repasse_base_id is not None:
        _exigir_staff_para_repasse(getattr(current_user, "role", None))
    mesmo_ent = False
    if payload.repasse_base_id is not None:
        mesmo_ent = getattr(saida, "repasse_base_id", None) == payload.repasse_base_id
    elif getattr(saida, "repasse_base_id", None) is not None:
        mesmo_ent = False
    else:
        if payload.motoboy_id is not None:
            mesmo_ent = saida.motoboy_id == payload.motoboy_id
        if not mesmo_ent and payload.entregador_id is not None:
            mesmo_ent = saida.entregador_id == payload.entregador_id
        if not mesmo_ent and payload.entregador:
            mesmo_ent = _normalizar_nome(payload.entregador) == _normalizar_nome(saida.entregador or "")
    if not mesmo_ent:
        return JSONResponse(
            status_code=409,
            content={
                "code": "TROCA_ENTREGADOR",
                "id_saida": saida.id_saida,
                "message": "Código já saiu com outro entregador.",
                "entregador_atual": saida.entregador,
                "username": saida.username,
            },
        )

    ctx_map = carregar_contexto_operacional(db, [saida.id_saida])
    data_operacional_anterior = _ctx_data_operacional(saida, ctx_map)
    hoje = _hoje_operacional()
    if data_operacional_anterior >= hoje:
        registrar_log_leitura_critico(
            sub_base=sub_base,
            username=username,
            origem="desconhecida",
            tipo="saida",
            codigo=saida.codigo,
            resultado="duplicado",
            role=getattr(current_user, "role", None),
            motoboy_id=saida.motoboy_id,
            id_saida=saida.id_saida,
            origem_app=payload.origem or "web",
            endpoint="/saidas/confirmar-nova-saida-mesmo-entregador",
        )
        return SaidaOut.model_validate(saida)

    data_hora_confirmacao = datetime.now()
    payload_historico = _montar_payload_nova_saida_mesmo_entregador(
        data_operacional_anterior=data_operacional_anterior,
        data_operacional_nova=hoje,
        id_motoboy=saida.motoboy_id,
        confirmado_por=username,
        origem=payload.origem or "desconhecida",
        data_hora_confirmacao=data_hora_confirmacao,
    )
    fluxo_sessoes = False
    owner_row = db.scalar(select(Owner).where(Owner.sub_base == sub_base))
    if owner_row is not None and saida.motoboy_id is not None:
        fluxo_sessoes = bool(getattr(owner_row, "confirmacao_saida_sessoes_habilitada", False))
    from saida_sessao_service import aplicar_nova_saida_mesmo_entregador

    sessao = aplicar_nova_saida_mesmo_entregador(
        db,
        saida=saida,
        sub_base=sub_base,
        user_id=getattr(current_user, "id", None),
        payload_historico=payload_historico,
        fluxo_ativo=fluxo_sessoes,
    )
    try:
        db.commit()
        db.refresh(saida)
    except Exception:
        db.rollback()
        raise HTTPException(500, "Erro ao confirmar nova saída para o mesmo motoboy.")

    registrar_log_leitura_critico(
        sub_base=sub_base,
        username=username,
        origem="desconhecida",
        tipo="saida",
        codigo=saida.codigo,
        resultado="nova_saida_mesmo_entregador_confirmada",
        role=getattr(current_user, "role", None),
        motoboy_id=saida.motoboy_id,
        id_saida=saida.id_saida,
        origem_app=payload.origem or "web",
        endpoint="/saidas/confirmar-nova-saida-mesmo-entregador",
    )
    from saida_sessao_service import campos_sessao_leitura

    out = SaidaOut.model_validate(saida).model_dump()
    out["fluxo_confirmacao_ativo"] = bool(fluxo_sessoes)
    out.update(campos_sessao_leitura(db, sessao))
    return out


def _lancar_avulso_impl(
    payload: LancarAvulsoIn,
    db: Session,
    current_user: User,
):
    from leitura_manual_auth import ensure_lancar_avulso_allowed, resolve_avulso_exige_foto

    ensure_lancar_avulso_allowed(db, current_user, contexto="saida")

    sub_base = current_user.sub_base
    username = current_user.username
    if not sub_base or not username:
        raise HTTPException(401, "Usuário inválido.")

    owner_valor = Decimal(getattr(current_user, "owner_valor", 0))
    role = int(getattr(current_user, "role", 0) or 0)

    motoboy_id: Optional[int] = None
    entregador_id: Optional[int] = None
    entregador_nome = ""
    repasse_base_id: Optional[int] = None
    base_repasse = None

    motoboy_row = None
    _validar_destino_exclusivo(payload.motoboy_id, payload.repasse_base_id)
    if payload.repasse_base_id is not None:
        _exigir_staff_para_repasse(role)
        owner_avulso = db.scalar(select(Owner).where(Owner.sub_base == sub_base))
        base_repasse = _resolve_base_repasse(
            db, sub_base, owner_avulso, int(payload.repasse_base_id)
        )
        repasse_base_id = int(base_repasse.id_base)
        entregador_nome = None
    elif payload.motoboy_id is not None:
        motoboy_row = _resolve_motoboy_for_subbase(db, sub_base, payload.motoboy_id)
        motoboy_id = motoboy_row.id_motoboy
        entregador_nome = _get_motoboy_nome(db, motoboy_row)
    elif payload.entregador_id is not None or (payload.entregador and payload.entregador.strip()):
        entregador_id, entregador_nome = _resolve_entregador(
            db,
            sub_base,
            entregador_id=payload.entregador_id,
            entregador_nome=payload.entregador,
        )
    elif role == 4 and getattr(current_user, "motoboy_id", None):
        motoboy_row = _resolve_motoboy_for_subbase(db, sub_base, int(current_user.motoboy_id))
        motoboy_id = motoboy_row.id_motoboy
        entregador_nome = _get_motoboy_nome(db, motoboy_row)
    else:
        raise HTTPException(
            status_code=422,
            detail={"code": "ENTREGADOR_OBRIGATORIO", "message": "Informe motoboy_id ou entregador_id/entregador."},
        )

    avulso_exige_foto = resolve_avulso_exige_foto(
        db,
        sub_base=sub_base,
        motoboy=motoboy_row,
        role=int(getattr(current_user, "role", 0) or 0),
    )
    from upload_storage_utils import MAX_FOTOS_POR_EVENTO_TENTATIVA

    foto_keys: List[str] = []
    for k in list(payload.foto_object_keys or []):
        kk = (k or "").strip()
        if kk and kk not in foto_keys:
            foto_keys.append(kk)
    single_key = (payload.foto_object_key or "").strip() or None
    if single_key and single_key not in foto_keys:
        foto_keys.insert(0, single_key)
    foto_keys = foto_keys[:MAX_FOTOS_POR_EVENTO_TENTATIVA]

    # Keys de foto avulsa devem vir do presign pending (evita apontar para arquivo inexistente/alheio).
    for kk in foto_keys:
        if not _PENDING_AVULSO_KEY_RE.match(kk):
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "FOTO_KEY_INVALIDA",
                    "message": "Foto inválida para lançamento avulso. Tire a foto novamente.",
                },
            )

    photo_ids_list: List[Optional[str]] = []
    raw_ids = list(payload.photo_ids or [])
    if payload.photo_id and not raw_ids:
        raw_ids = [payload.photo_id]
    for i, _k in enumerate(foto_keys):
        pid = (raw_ids[i] if i < len(raw_ids) else None) or None
        photo_ids_list.append((str(pid).strip() or None) if pid is not None else None)

    if avulso_exige_foto and not foto_keys:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "FOTO_OBRIGATORIA",
                "message": "É necessário enviar foto ao lançar avulso.",
            },
        )

    quantidade = int(payload.quantidade or 0)
    if quantidade < 1:
        raise HTTPException(
            status_code=422,
            detail={"code": "QUANTIDADE_INVALIDA", "message": "Quantidade mínima é 1."},
        )

    from avulso_campos_service import (
        build_label_amigavel,
        create_lote,
        owner_exige_selecao_avulso,
        persist_valores_para_saidas,
        resolve_campos_ativos,
        validate_campos_payload,
    )

    motivo = (payload.motivo_excepcional or "").strip()
    exige_selecao = owner_exige_selecao_avulso(db, sub_base)
    if exige_selecao and not motivo:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "AVULSO_SELECAO_OBRIGATORIA",
                "message": "Com Coleta ou Entrada ativos, selecione um avulso pendente. Para cadastrar fora do fluxo, informe o motivo.",
            },
        )

    contexto = "SAIDA_AVULSO"
    campos_cfg = resolve_campos_ativos(db, sub_base=sub_base, contexto=contexto)
    valores_norm = validate_campos_payload(
        campos_cfg,
        payload.campos,
        identificacao_legado=payload.identificacao,
    )
    origem_lote = "saida_excecao" if motivo else "saida"
    lote_row = create_lote(
        db,
        sub_base=sub_base,
        origem=origem_lote,
        quantidade=quantidade,
        criado_por=getattr(current_user, "id", None),
        motivo_excepcional=motivo or None,
    )

    label_norm = _normalizar_label_avulso(payload.identificacao)
    codigos: List[str] = []
    saidas_criadas: List[dict] = []
    from saida_transferencia_service import eh_staff_role

    staff_atribuindo = eh_staff_role(role)
    status_inicial = STATUS_SAIU_PARA_ENTREGA if motoboy_id else "saiu"
    # Staff: sempre SAIU_PARA_ENTREGA sem sessão. Motoboy: flag on → AGUARDANDO.
    if motoboy_id and (not staff_atribuindo) and fluxo_confirmacao_ativo(db, sub_base):
        status_inicial = STATUS_AGUARDANDO_CONFIRMACAO
    if repasse_base_id is not None:
        status_inicial = STATUS_ENVIADO_PARA_BASE
    servico = canonicalize_servico("Avulso")
    excepcional = bool(motivo)

    try:
        for _ in range(quantidade):
            codigo = _gerar_codigo_avulso(db, label_norm)
            row = Saida(
                sub_base=sub_base,
                username=username,
                entregador=entregador_nome,
                entregador_id=entregador_id,
                motoboy_id=motoboy_id,
                repasse_base_id=repasse_base_id,
                codigo=codigo,
                servico=servico,
                status=status_inicial,
                base=(payload.identificacao or "").strip() or None,
                avulso_lote_id=int(lote_row.id),
                avulso_criado_excepcional=excepcional,
            )
            db.add(row)
            db.flush()
            if status_inicial == STATUS_AGUARDANDO_CONFIRMACAO and motoboy_id:
                incluir_saida_na_sessao(
                    db,
                    saida=row,
                    sub_base=sub_base,
                    motoboy_id=int(motoboy_id),
                    user_id=getattr(current_user, "id", None),
                    flag_ja_validada=True,
                )
            db.add(
                SaidaHistorico(
                    id_saida=row.id_saida,
                    evento="avulso_criado_excepcional_saida" if excepcional else "lancar_avulso",
                    status_novo=status_inicial,
                    user_id=getattr(current_user, "id", None),
                    payload=json.dumps(
                        {
                            "identificacao": (payload.identificacao or "").strip() or None,
                            "codigo": codigo,
                            "motivo_excepcional": motivo or None,
                            "campos": valores_norm,
                            "repasse_base_id": repasse_base_id,
                        },
                        ensure_ascii=False,
                    ),
                )
            )
            if repasse_base_id is not None:
                db.add(
                    SaidaHistorico(
                        id_saida=row.id_saida,
                        evento="enviado_para_base",
                        status_novo=status_inicial,
                        user_id=getattr(current_user, "id", None),
                        payload=json.dumps(
                            {
                                "repasse_base_id": repasse_base_id,
                                "base": getattr(base_repasse, "base", None),
                            },
                            ensure_ascii=False,
                        ),
                    )
                )
            db.add(
                OwnerCobrancaItem(
                    sub_base=sub_base,
                    id_coleta=None,
                    id_saida=row.id_saida,
                    valor=owner_valor,
                )
            )
            if foto_keys:
                from upload_storage_utils import build_foto_item, serialize_foto_items

                foto_payload = serialize_foto_items(
                    [
                        build_foto_item(
                            key=key,
                            evento="lancar_avulso",
                            tentativa=1,
                            photo_id=photo_ids_list[i] if i < len(photo_ids_list) else None,
                        )
                        for i, key in enumerate(foto_keys)
                    ]
                )
                db.add(
                    SaidaDetail(
                        id_saida=row.id_saida,
                        id_entregador=motoboy_id or entregador_id or 0,
                        status=status_inicial,
                        tentativa=1,
                        foto_url=foto_payload,
                    )
                )
            codigos.append(codigo)
            saidas_criadas.append(
                {
                    "id_saida": int(row.id_saida),
                    "codigo": codigo,
                    "servico": servico,
                    "status": status_inicial,
                }
            )
        persist_valores_para_saidas(
            db,
            id_saidas=[s["id_saida"] for s in saidas_criadas],
            campos_cfg=campos_cfg,
            valores_norm=valores_norm,
        )
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Erro ao lançar avulso: {e}")

    if motoboy_id and saidas_criadas:
        from saida_transferencia_service import eh_staff_role as _eh_staff_push

        if _eh_staff_push(role):
            for item in saidas_criadas:
                row_push = db.get(Saida, int(item["id_saida"]))
                if row_push is None:
                    continue
                _enqueue_atribuicao_push_externa(
                    db,
                    current_user=current_user,
                    sub_base=sub_base,
                    motoboy_id=motoboy_id,
                    codigo=item.get("codigo"),
                    saida=row_push,
                )
        else:
            _enqueue_atribuicao_push_externa(
                db,
                current_user=current_user,
                sub_base=sub_base,
                motoboy_id=motoboy_id,
                codigo=codigos[0] if len(codigos) == 1 else None,
            )
            for _ in range(max(0, len(codigos) - 1)):
                _enqueue_atribuicao_push_externa(
                    db,
                    current_user=current_user,
                    sub_base=sub_base,
                    motoboy_id=motoboy_id,
                    codigo=None,
                )

    labels = [
        build_label_amigavel(
            codigo,
            base_legado=payload.identificacao,
            campos_cfg=campos_cfg,
            valores=valores_norm,
        )
        for codigo in codigos
    ]
    qtd = len(codigos)
    msg = "1 avulso lançado com sucesso." if qtd == 1 else f"{qtd} avulsos lançados com sucesso."
    return {
        "quantidade_criada": qtd,
        "codigos": codigos,
        "saidas": saidas_criadas,
        "mensagem": msg,
        "avulso_exige_foto": avulso_exige_foto,
        "lote_id": int(lote_row.id),
        "labels": labels,
        "criado_excepcional": excepcional,
    }


@router.post("/pedidos/lancar-avulso", response_model=LancarAvulsoOut)
def lancar_avulso_legacy(
    payload: LancarAvulsoIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return _lancar_avulso_impl(payload, db, current_user)


@pedidos_router.post("/lancar-avulso", response_model=LancarAvulsoOut)
def lancar_avulso(
    payload: LancarAvulsoIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return _lancar_avulso_impl(payload, db, current_user)


# ============================================================
# LISTAR — helpers (fast path por código exato + item JSON)
# ============================================================

def _listar_resposta_vazia() -> Dict[str, Any]:
    return {"total": 0, "sumShopee": 0, "sumMercado": 0, "sumAvulso": 0, "items": []}


def _normalizar_codigo_busca_listar(codigo: str) -> str:
    codigo_norm, _, _ = normalize_codigo(codigo.strip(), strict_qr=False)
    if codigo_norm is None:
        codigo_norm = codigo.strip().upper()
    return codigo_norm


def _buscar_saida_codigo_exato(db: Session, sub_base: str, codigo_norm: str) -> Optional[Saida]:
    row = db.scalar(
        select(Saida)
        .where(
            Saida.sub_base == sub_base,
            Saida.codigo == codigo_norm,
        )
        .limit(1)
    )
    if row is not None:
        return row
    codigo_upper = codigo_norm.upper()
    return db.scalar(
        select(Saida)
        .where(
            Saida.sub_base == sub_base,
            func.upper(Saida.codigo) == codigo_upper,
        )
        .limit(1)
    )


def _contar_servico_listar(servico: Optional[str]) -> Tuple[int, int, int]:
    srv = (servico or "").strip().lower()
    if ("shopee" in srv) or ("spx" in srv):
        return 1, 0, 0
    if (
        ("mercado livre" in srv)
        or ("mercado_livre" in srv)
        or ("mercadolivre" in srv)
        or (" ml" in f" {srv}")
        or ("flex" in srv)
    ):
        return 0, 1, 0
    return 0, 0, 1


def _montar_item_listar_saida(
    row: Saida,
    op_ctx: Optional[SaidaOperacionalContext],
    nome_executor: Optional[str],
) -> Dict[str, Any]:
    from saida_operacional_pure import apresentar_situacao_acao

    apresentado = apresentar_situacao_acao(
        status=row.status,
        acao_label=(op_ctx.acao_label if op_ctx else None),
        acao_codigo=(op_ctx.ultimo_evento if op_ctx else None),
    )
    return {
        "id_saida": row.id_saida,
        "timestamp": row.timestamp,
        "data": row.data.isoformat() if getattr(row, "data", None) else None,
        "data_hora_acao": (op_ctx.ultimo_evento_ts if op_ctx else None) or row.timestamp,
        **apresentado,
        "executado_por": (op_ctx.executado_por if op_ctx else None) or "—",
        "sub_base": row.sub_base,
        "username": (op_ctx.ultimo_ator_username if op_ctx else None) or row.username,
        "entregador": nome_executor or row.entregador,
        "entregador_id": getattr(row, "entregador_id", None),
        "motoboy_id": getattr(row, "motoboy_id", None),
        "repasse_base_id": getattr(row, "repasse_base_id", None),
        "codigo": row.codigo,
        "codigo_exibicao": row.codigo,
        "servico": row.servico,
        "status": row.status,
        "base": row.base,
        "is_grande": getattr(row, "is_grande", False) or False,
        "categoria_g_id": getattr(row, "categoria_g_id", None),
    }


def _enriquecer_categoria_g_items(
    db: Session,
    *,
    sub_base: str,
    items: List[Dict[str, Any]],
) -> None:
    """Preenche categoria_g_nome; G legado sem categoria aparece na categoria padrão."""
    if not any(it.get("is_grande") for it in items):
        for it in items:
            it["categoria_g_id"] = None
            it["categoria_g_nome"] = None
        return
    nomes = nomes_por_categoria(db, sub_base)
    padrao_id = padrao_id_ou_none(db, sub_base)
    for it in items:
        if not it.get("is_grande"):
            cid = None
        else:
            cid = it.get("categoria_g_id") or padrao_id
        it["categoria_g_id"] = cid
        it["categoria_g_nome"] = nomes.get(cid) if cid is not None else None


def _enriquecer_codigo_exibicao_items(
    db: Session,
    *,
    sub_base: str,
    items: List[Dict[str, Any]],
) -> None:
    """Preenche codigo_exibicao com identificação amigável nos avulsos da página."""
    if not items:
        return
    from types import SimpleNamespace

    from avulso_campos_service import labels_exibicao_por_saidas

    row_ns = []
    for it in items:
        cod = str(it.get("codigo") or "")
        srv = str(it.get("servico") or "").lower()
        sid = it.get("id_saida")
        if sid is None:
            continue
        if not (cod.upper().startswith("AVULSO-") or "avulso" in srv):
            continue
        row_ns.append(
            SimpleNamespace(
                id_saida=int(sid),
                codigo=cod,
                base=it.get("base"),
            )
        )
    if not row_ns:
        return
    labels = labels_exibicao_por_saidas(db, sub_base=sub_base, rows=row_ns)
    for it in items:
        sid = it.get("id_saida")
        if sid is None:
            continue
        label = labels.get(int(sid))
        if label:
            it["codigo_exibicao"] = label



def _status_aliases_from_tokens(status_: Optional[List[str]]) -> List[str]:
    status_tokens_raw = [
        t for t in _parse_multi_values(status_) if _norm_text(t) not in {"", "(todos)", "todos", "all"}
    ]
    return sorted(
        {
            alias
            for token in status_tokens_raw
            for alias in _status_group_aliases(token)
        }
    )


def _servico_tokens_from_param(servico: Optional[List[str]]) -> List[str]:
    return [
        _norm_text(t)
        for t in _parse_multi_values(servico)
        if _norm_text(t) not in {"", "(todos)", "todos", "all"}
    ]


def _saida_passa_filtro_status(row: Saida, status_aliases: List[str]) -> bool:
    if not status_aliases:
        return True
    status_norm = _norm_text(row.status or "").replace("_", " ")
    return any(_norm_text(alias).replace("_", " ") == status_norm for alias in status_aliases)


def _saida_passa_filtro_servico(row: Saida, servico_tokens: List[str]) -> bool:
    if not servico_tokens:
        return True
    srv = (row.servico or "").strip().lower()
    for srv_norm in servico_tokens:
        if srv_norm == "shopee":
            if ("shopee" in srv) or ("spx" in srv):
                return True
        elif srv_norm in ("mercado livre", "mercadolivre", "mercado_livre", "mercado", "ml", "flex"):
            if (
                ("mercado livre" in srv)
                or ("mercado_livre" in srv)
                or ("mercadolivre" in srv)
                or (" ml" in f" {srv}")
                or ("flex" in srv)
            ):
                return True
        elif srv_norm == "avulso":
            if ("shopee" not in srv and "spx" not in srv) and not (
                ("mercado livre" in srv)
                or ("mercado_livre" in srv)
                or ("mercadolivre" in srv)
                or (" ml" in f" {srv}")
                or ("flex" in srv)
            ):
                return True
        elif _norm_text(row.servico or "") == srv_norm:
            return True
    return False


def _saida_passa_filtro_base(row: Saida, base: Optional[str]) -> bool:
    if not base or not base.strip() or base.lower() == "(todas)":
        return True
    return _norm_text(row.base or "") == _norm_text(base.strip())


def _resolver_criterio_data(value: Optional[str]) -> str:
    try:
        return normalizar_criterio_data(value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _saida_passa_filtro_periodo(
    row: Saida,
    ctx: Optional[SaidaOperacionalContext],
    de: Optional[date],
    ate: Optional[date],
    criterio_data: str = CRITERIO_DATA_OPERACIONAL,
) -> bool:
    if deve_excluir_saida_operacional(ctx):
        return False
    if criterio_data == CRITERIO_DATA_ENTRADA:
        dia = getattr(row, "data", None)
        if dia is None and getattr(row, "timestamp", None) is not None:
            dia = row.timestamp.date()
        if dia is None:
            return False
    elif criterio_data == CRITERIO_DATA_LEITURA:
        # Busca por código também exige o timestamp da saída no período selecionado.
        if not timestamp_dentro_do_periodo(getattr(row, "timestamp", None), de, ate):
            return False
        ts = timestamp_operacional_saida(ctx, row.timestamp)
        if ts is None:
            return False
        dia = ts.date()
    else:
        # Mesma regra do CTE / filtrar_ordenar_agregar_listagem (última ação primeiro).
        ts = timestamp_dia_consulta_listagem(ctx, row.timestamp)
        if ts is None:
            return False
        dia = ts.date()
    if de is not None and dia < de:
        return False
    if ate is not None and dia > ate:
        return False
    return True


def _build_acao_filter_sets(acao: Optional[List[str]]) -> Tuple[set, set]:
    acao_tokens = [
        _norm_text(t).replace("_", " ") for t in _parse_multi_values(acao)
        if _norm_text(t) not in {"", "(todos)", "todos", "all"}
    ]
    allowed_eventos: set = set()
    allowed_labels: set = set()
    for token in acao_tokens:
        token_norm = " ".join(token.split())
        token_key = token_norm.replace(" ", "_")
        allowed_eventos.add(token_key)
        allowed_labels.add(token_norm)
        label_canonico = rotulo_acao_evento(token_key)
        if label_canonico:
            allowed_labels.add(_norm_text(label_canonico))
        if token_key in {"reatribuido", "reatribuido_em_rota"}:
            allowed_eventos.add("reatribuido")
            allowed_eventos.add("reatribuido_em_rota")
            allowed_labels.add(_norm_text(rotulo_acao_evento("reatribuido") or ""))
            allowed_labels.add(_norm_text(rotulo_acao_evento("reatribuido_em_rota") or ""))
    return allowed_eventos, allowed_labels


def _saida_passa_filtro_acao(
    ctx: Optional[SaidaOperacionalContext],
    allowed_eventos: set,
    allowed_labels: set,
) -> bool:
    if not allowed_eventos and not allowed_labels:
        return True
    if ctx is None:
        return False
    equiv = _norm_text(_acao_equivalente(ctx.ultimo_evento)).replace("_", " ")
    if equiv in allowed_labels:
        return True
    if _norm_text(ctx.acao_label or "") in allowed_labels:
        return True
    if _acao_equivalente(ctx.ultimo_evento) in allowed_eventos:
        return True
    return False


def _listar_saidas_codigo_exato(
    db: Session,
    sub_base: str,
    codigo: str,
    de: Optional[date],
    ate: Optional[date],
    base: Optional[str],
    entregador: Optional[str],
    status_: Optional[List[str]],
    servico: Optional[List[str]],
    acao: Optional[List[str]],
    somente_g: Optional[bool],
    limit: Optional[int],
    offset: int,
    categoria_g_id: Optional[int] = None,
    criterio_data: str = CRITERIO_DATA_OPERACIONAL,
) -> Dict[str, Any]:
    codigo_norm = _normalizar_codigo_busca_listar(codigo)
    row = _buscar_saida_codigo_exato(db, sub_base, codigo_norm)
    if row is None:
        return _listar_resposta_vazia()

    op_ctx_map = carregar_contexto_operacional(db, [row.id_saida])
    ctx = op_ctx_map.get(int(row.id_saida))

    entregador_filter_norm = ""
    if entregador and entregador.strip() and entregador.lower() != "(todos)":
        entregador_filter_norm = _norm_text(entregador)

    status_aliases = _status_aliases_from_tokens(status_)
    servico_tokens = _servico_tokens_from_param(servico)
    allowed_eventos, allowed_labels = _build_acao_filter_sets(acao)

    if somente_g and not (getattr(row, "is_grande", False) or False):
        return _listar_resposta_vazia()
    if categoria_g_id is not None and not (
        getattr(row, "is_grande", False) and row.categoria_g_id == categoria_g_id
    ):
        return _listar_resposta_vazia()
    if not _saida_passa_filtro_base(row, base):
        return _listar_resposta_vazia()
    if not _saida_passa_filtro_status(row, status_aliases):
        return _listar_resposta_vazia()
    if not _saida_passa_filtro_servico(row, servico_tokens):
        return _listar_resposta_vazia()
    if not _saida_passa_filtro_periodo(row, ctx, de, ate, criterio_data=criterio_data):
        return _listar_resposta_vazia()
    if entregador_filter_norm:
        nome_exec = _nome_executor_atual(db, row) or row.entregador
        if _norm_text(nome_exec or "") != entregador_filter_norm:
            return _listar_resposta_vazia()
    if not _saida_passa_filtro_acao(ctx, allowed_eventos, allowed_labels):
        return _listar_resposta_vazia()

    sumShopee, sumMercado, sumAvulso = _contar_servico_listar(row.servico)
    items: List[Dict[str, Any]] = []
    if offset == 0 and (limit is None or limit > 0):
        nome_executor = _nome_executor_atual(db, row)
        items = [_montar_item_listar_saida(row, ctx, nome_executor)]
        _enriquecer_codigo_exibicao_items(db, sub_base=sub_base, items=items)
        _enriquecer_categoria_g_items(db, sub_base=sub_base, items=items)

    return {
        "total": 1,
        "sumShopee": sumShopee,
        "sumMercado": sumMercado,
        "sumAvulso": sumAvulso,
        "items": items,
    }


def _listar_saidas_codigo_parcial(
    db: Session,
    *,
    sub_base: str,
    codigo: Optional[str],
    localizar: Optional[str],
    de: Optional[date],
    ate: Optional[date],
    base: Optional[str],
    entregador: Optional[str],
    status_: Optional[List[str]],
    servico: Optional[List[str]],
    acao: Optional[List[str]],
    somente_g: Optional[bool],
    limit: Optional[int],
    offset: int,
    categoria_g_id: Optional[int] = None,
    criterio_data: str = CRITERIO_DATA_OPERACIONAL,
) -> Dict[str, Any]:
    """Prefixo/contém em codigo — caminho leve para o cascade do app mobile.

    Evita o CTE operacional da listagem D-15 (que sem período varre a sub_base inteira).
    """
    lim = 20 if limit is None else max(0, min(int(limit), 50))
    off = max(0, int(offset or 0))

    stmt = select(Saida).where(Saida.sub_base == sub_base)

    if codigo and codigo.strip():
        codigo_norm = _normalizar_codigo_busca_listar(codigo)
        stmt = stmt.where(
            or_(
                Saida.codigo == codigo_norm,
                Saida.codigo.ilike(f"{codigo_norm}%"),
            )
        )
    elif localizar and localizar.strip():
        # Contém em código + campos de identificação do avulso (nome/CEP/etc.).
        # Antes só buscava em s.codigo — nome/CEP nunca encontravam o pedido.
        q = f"%{localizar.strip()}%"
        variants = _localizar_avulso_variants(localizar)

        def _ua_ilike(col):
            return func.unaccent(func.lower(func.coalesce(col, ""))).ilike(
                func.unaccent(func.lower(q))
            )

        or_conds = [
            Saida.codigo.ilike(q),
            _ua_ilike(Saida.base),
            _ua_ilike(Saida.username),
            _ua_ilike(Saida.entregador),
            _ua_ilike(Saida.servico),
            _ua_ilike(Saida.status),
        ]
        avulso_ex = _orm_localizar_avulso_exists(sub_base, variants)
        if avulso_ex is not None:
            or_conds.append(avulso_ex)
        detail_ex = _orm_localizar_detail_exists(localizar, variants)
        if detail_ex is not None:
            or_conds.append(detail_ex)
        ml_id_cond = _orm_localizar_ml_id(localizar)
        if ml_id_cond is not None:
            or_conds.append(ml_id_cond)
        stmt = stmt.where(or_(*or_conds))
    else:
        return _listar_resposta_vazia()

    if criterio_data == CRITERIO_DATA_ENTRADA:
        if de is not None:
            stmt = stmt.where(Saida.data >= de)
        if ate is not None:
            stmt = stmt.where(Saida.data <= ate)
    else:
        if de is not None:
            stmt = stmt.where(Saida.timestamp >= datetime.combine(de, datetime.min.time()))
        if ate is not None:
            stmt = stmt.where(
                Saida.timestamp < datetime.combine(ate + timedelta(days=1), datetime.min.time())
            )
    if somente_g:
        stmt = stmt.where(Saida.is_grande.is_(True))
    if categoria_g_id is not None:
        stmt = stmt.where(Saida.is_grande.is_(True), Saida.categoria_g_id == categoria_g_id)

    stmt = stmt.order_by(Saida.timestamp.desc(), Saida.id_saida.desc())

    # Busca um pouco além da página para saber se há mais resultados.
    fetch_cap = min(off + lim + 30, 80)
    rows = list(db.scalars(stmt.limit(fetch_cap)).all())

    status_aliases = _status_aliases_from_tokens(status_)
    servico_tokens = _servico_tokens_from_param(servico)
    entregador_filter_norm = ""
    if entregador and entregador.strip() and entregador.lower() != "(todos)":
        entregador_filter_norm = _norm_text(entregador)
    allowed_eventos, allowed_labels = _build_acao_filter_sets(acao)

    ids = [int(r.id_saida) for r in rows]
    op_ctx_map = carregar_contexto_operacional(db, ids) if ids else {}

    filtradas: List[Saida] = []
    for row in rows:
        ctx = op_ctx_map.get(int(row.id_saida))
        if deve_excluir_saida_operacional(ctx):
            continue
        if not _saida_passa_filtro_base(row, base):
            continue
        if not _saida_passa_filtro_status(row, status_aliases):
            continue
        if not _saida_passa_filtro_servico(row, servico_tokens):
            continue
        if not _saida_passa_filtro_periodo(row, ctx, de, ate, criterio_data=criterio_data):
            continue
        if entregador_filter_norm:
            nome_exec = _nome_executor_atual(db, row) or row.entregador
            if _norm_text(nome_exec or "") != entregador_filter_norm:
                continue
        if not _saida_passa_filtro_acao(ctx, allowed_eventos, allowed_labels):
            continue
        filtradas.append(row)

    page_rows = filtradas[off : off + lim] if lim else filtradas[off:]
    total = len(filtradas)
    # Se ainda havia linhas no banco além do fetch_cap, total é pelo menos esse piso.
    if len(rows) >= fetch_cap:
        total = max(total, off + lim + 1)

    sumShopee = sumMercado = sumAvulso = 0
    for row in filtradas:
        a, b, c = _contar_servico_listar(row.servico)
        sumShopee += a
        sumMercado += b
        sumAvulso += c

    items: List[Dict[str, Any]] = []
    for row in page_rows:
        ctx = op_ctx_map.get(int(row.id_saida))
        nome_executor = _nome_executor_atual(db, row)
        items.append(_montar_item_listar_saida(row, ctx, nome_executor))
    _enriquecer_codigo_exibicao_items(db, sub_base=sub_base, items=items)
    _enriquecer_categoria_g_items(db, sub_base=sub_base, items=items)

    return {
        "total": int(total),
        "sumShopee": sumShopee,
        "sumMercado": sumMercado,
        "sumAvulso": sumAvulso,
        "items": items,
    }


# ============================================================
# GET — LISTAR SAÍDAS (COM CONTADORES)
# ============================================================

@router.get("/listar")
def listar_saidas(
    de: Optional[date] = Query(None),
    ate: Optional[date] = Query(None),
    criterio_data: Optional[str] = Query(None),
    base: Optional[str] = Query(None),
    username: Optional[str] = Query(None),
    entregador: Optional[str] = Query(None),
    status_: Optional[List[str]] = Query(None, alias="status"),
    codigo: Optional[str] = Query(None),
    servico: Optional[List[str]] = Query(None),
    acao: Optional[List[str]] = Query(None),
    localizar: Optional[str] = Query(None),
    somente_g: Optional[bool] = Query(None),
    categoria_g_id: Optional[int] = Query(None),
    codigo_exato: bool = Query(False),
    limit: Optional[int] = Query(None),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    sub_base = current_user.sub_base
    if not sub_base:
        raise HTTPException(status_code=401, detail="Usuário inválido.")

    criterio = _resolver_criterio_data(criterio_data)

    if codigo and codigo.strip() and codigo_exato:
        return _listar_saidas_codigo_exato(
            db=db,
            sub_base=sub_base,
            codigo=codigo,
            de=de,
            ate=ate,
            base=base,
            entregador=entregador,
            status_=status_,
            servico=servico,
            acao=acao,
            somente_g=somente_g,
            categoria_g_id=categoria_g_id,
            limit=limit,
            offset=offset,
            criterio_data=criterio,
        )

    # Prefixo (codigo sem codigo_exato) e contém (localizar) — usados pelo cascade
    # do app mobile. Caminho leve: NÃO usar o CTE D-15 completo (sem período
    # isso varria a sub_base inteira e gerava timeout / "Falha ao buscar registros").
    if (codigo and codigo.strip() and not codigo_exato) or (localizar and localizar.strip() and not (codigo and codigo.strip())):
        return _listar_saidas_codigo_parcial(
            db,
            sub_base=sub_base,
            codigo=codigo,
            localizar=localizar,
            de=de,
            ate=ate,
            base=base,
            entregador=entregador,
            status_=status_,
            servico=servico,
            acao=acao,
            somente_g=somente_g,
            categoria_g_id=categoria_g_id,
            limit=limit,
            offset=offset,
            criterio_data=criterio,
        )

    # Caminho otimizado: colunas leves + histórico em tuplas + paginação/totais
    # no mesmo conjunto lógico, enriquecendo apenas a página.
    result = listar_saidas_paginado(
        db,
        sub_base=sub_base,
        de=de,
        ate=ate,
        base=base,
        entregador=entregador,
        status_=status_,
        codigo=codigo,
        servico=servico,
        acao=acao,
        localizar=localizar,
        somente_g=somente_g,
        categoria_g_id=categoria_g_id,
        codigo_exato=codigo_exato,
        limit=limit,
        offset=offset,
        montar_item=_montar_item_listar_saida,
        criterio_data=criterio,
    )
    # Campo interno de diagnóstico — não faz parte do contrato da API.
    result.pop("_cache", None)
    _enriquecer_codigo_exibicao_items(
        db, sub_base=sub_base, items=result.get("items") or []
    )
    _enriquecer_categoria_g_items(db, sub_base=sub_base, items=result.get("items") or [])
    return result


def _listar_saidas_para_exportar(
    db: Session,
    *,
    sub_base: str,
    de: Optional[date],
    ate: Optional[date],
    base: Optional[str],
    entregador: Optional[str],
    status_: Optional[List[str]],
    codigo: Optional[str],
    servico: Optional[List[str]],
    acao: Optional[List[str]],
    localizar: Optional[str],
    somente_g: Optional[bool],
    codigo_exato: bool,
    categoria_g_id: Optional[int] = None,
    criterio_data: str = CRITERIO_DATA_OPERACIONAL,
) -> Dict[str, Any]:
    """Mesmos filtros de GET /listar, sem o teto da página da tela."""
    if codigo and codigo.strip() and codigo_exato:
        return _listar_saidas_codigo_exato(
            db=db,
            sub_base=sub_base,
            codigo=codigo,
            de=de,
            ate=ate,
            base=base,
            entregador=entregador,
            status_=status_,
            servico=servico,
            acao=acao,
            somente_g=somente_g,
            categoria_g_id=categoria_g_id,
            limit=MAX_EXPORTAR_LIMIT,
            offset=0,
            criterio_data=criterio_data,
        )
    result = listar_saidas_paginado(
        db,
        sub_base=sub_base,
        de=de,
        ate=ate,
        base=base,
        entregador=entregador,
        status_=status_,
        codigo=codigo,
        servico=servico,
        acao=acao,
        localizar=localizar,
        somente_g=somente_g,
        categoria_g_id=categoria_g_id,
        codigo_exato=False,
        limit=MAX_EXPORTAR_LIMIT,
        offset=0,
        montar_item=_montar_item_listar_saida,
        limit_cap=MAX_EXPORTAR_LIMIT,
        use_cache=False,
        criterio_data=criterio_data,
    )
    result.pop("_cache", None)
    _enriquecer_categoria_g_items(db, sub_base=sub_base, items=result.get("items") or [])
    return result


@router.post("/exportar")
def exportar_saidas(
    body: SaidaExportarIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Exporta o conjunto filtrado da tela de Registros (CSV ou XLSX)."""
    sub_base = current_user.sub_base
    if not sub_base:
        raise HTTPException(status_code=401, detail="Usuário inválido.")

    criterio = _resolver_criterio_data(body.criterio_data)

    try:
        listed = _listar_saidas_para_exportar(
            db,
            sub_base=sub_base,
            de=body.de,
            ate=body.ate,
            base=body.base,
            entregador=body.entregador,
            status_=body.status,
            codigo=body.codigo,
            servico=body.servico,
            acao=body.acao,
            localizar=body.localizar,
            somente_g=body.somente_g,
            categoria_g_id=body.categoria_g_id,
            codigo_exato=bool(body.codigo_exato),
            criterio_data=criterio,
        )
        validar_total_exportacao(int(listed.get("total") or 0))
        payload, filename, media_type = gerar_arquivo(
            body.formato,
            body.colunas,
            listed.get("items") or [],
        )
    except ExportarSaidasError as exc:
        raise HTTPException(status_code=400, detail=exc.message) from exc

    return Response(
        content=payload,
        media_type=media_type,
        headers={
            "Content-Disposition": content_disposition(filename),
            "Cache-Control": "no-store",
        },
    )


# ============================================================
# GET — DETALHE COMPLETO (SAÍDA + SAIDAS_DETAIL)
# ============================================================

@router.get("/{id_saida}", response_model=SaidaDetalheCompletoOut)
def get_saida_detalhe(
    id_saida: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Retorna a saída com o detalhe (saidas_detail) para a tela de registros."""
    sub_base = current_user.sub_base
    if not sub_base:
        raise HTTPException(status_code=401, detail="Usuário inválido.")
    obj = _get_owned_saida(db, sub_base, id_saida)
    detail_row = db.scalar(
        select(SaidaDetail)
        .where(SaidaDetail.id_saida == id_saida)
        .order_by(SaidaDetail.id_detail.desc())
        .limit(1)
    )
    detail_out = None
    if detail_row:
        foto_items = parse_foto_items(detail_row.foto_url)
        foto_urls_list = [str(item.get("key")) for item in foto_items if item.get("key")]
        fotos_out: List[Dict[str, Any]] = []
        for item in foto_items:
            key = str(item.get("key") or "").strip()
            if not key:
                continue
            entry: Dict[str, Any] = {
                "key": key,
                "evento": str(item.get("evento") or "legacy"),
                "tentativa": int(item.get("tentativa") or 1),
            }
            if item.get("photo_id"):
                entry["photo_id"] = item["photo_id"]
            if item.get("created_at"):
                entry["created_at"] = item["created_at"]
            fotos_out.append(entry)
        detail_out = SaidaDetailOut(
            id_saida=detail_row.id_saida,
            id_entregador=detail_row.id_entregador,
            status=detail_row.status,
            tentativa=detail_row.tentativa,
            motivo_ocorrencia=detail_row.motivo_ocorrencia,
            observacao_ocorrencia=detail_row.observacao_ocorrencia,
            tipo_recebedor=detail_row.tipo_recebedor,
            nome_recebedor=detail_row.nome_recebedor,
            tipo_documento=detail_row.tipo_documento,
            numero_documento=detail_row.numero_documento,
            observacao_entrega=detail_row.observacao_entrega,
            dest_nome=detail_row.dest_nome,
            dest_rua=detail_row.dest_rua,
            dest_numero=detail_row.dest_numero,
            dest_complemento=detail_row.dest_complemento,
            dest_bairro=detail_row.dest_bairro,
            dest_cidade=detail_row.dest_cidade,
            dest_estado=detail_row.dest_estado,
            dest_cep=detail_row.dest_cep,
            dest_contato=detail_row.dest_contato,
            endereco_formatado=detail_row.endereco_formatado,
            endereco_origem=detail_row.endereco_origem,
            foto_urls=foto_urls_list or None,
            fotos=fotos_out or None,
        )
    executor_nome = _nome_executor_atual(db, obj) or obj.entregador
    bloqueio = snapshot_bloqueio_ausencias(db, obj.id_saida)
    codigo_exibicao = obj.codigo
    cod_up = str(obj.codigo or "").upper()
    srv_low = str(obj.servico or "").lower()
    if cod_up.startswith("AVULSO-") or "avulso" in srv_low:
        from avulso_campos_service import (
            build_label_amigavel,
            resolve_campos_ativos,
            valores_por_saida,
        )

        campos_cfg = resolve_campos_ativos(db, sub_base=sub_base, contexto="TODOS_AVULSO")
        codigo_exibicao = build_label_amigavel(
            obj.codigo,
            base_legado=obj.base,
            campos_cfg=campos_cfg,
            valores=valores_por_saida(db, int(obj.id_saida)),
        )
    return SaidaDetalheCompletoOut(
        id_saida=obj.id_saida,
        timestamp=obj.timestamp,
        data=obj.data,
        sub_base=obj.sub_base,
        username=obj.username,
        entregador=executor_nome,
        motoboy_id=obj.motoboy_id,
        repasse_base_id=getattr(obj, "repasse_base_id", None),
        repasse_base_nome=_nome_base_repasse(db, getattr(obj, "repasse_base_id", None)),
        data_hora_entrega=obj.data_hora_entrega,
        ausencias_total=bloqueio["ausencias_total"],
        bloqueado_ausencias=bloqueio["bloqueado_ausencias"],
        codigo=obj.codigo,
        codigo_exibicao=codigo_exibicao,
        servico=obj.servico,
        status=obj.status,
        base=obj.base,
        is_grande=getattr(obj, "is_grande", False) or False,
        ml_shipment_id=obj.ml_shipment_id,
        ml_order_id=obj.ml_order_id,
        ml_pack_id=obj.ml_pack_id,
        shopee_order_sn=obj.shopee_order_sn,
        plataforma_cancelado_em=obj.plataforma_cancelado_em,
        data_venda=obj.data_venda,
        conta_nickname=_conta_nickname_seller(db, obj),
        detail=detail_out,
        coletora_entrega=_visao_prova_coletora(db, obj, sub_base),
        **_categoria_g_detalhe(db, obj),
    )


def _visao_prova_coletora(db: Session, obj: Saida, sub_base: str):
    from hub_copia import visao_prova_coletora
    from models import Owner

    owner = db.scalar(select(Owner).where(Owner.sub_base == sub_base))
    return visao_prova_coletora(db, obj, owner)


def _conta_nickname_seller(db: Session, obj: Saida) -> Optional[str]:
    """Nickname da conta ML (ou nome da loja Shopee) vinculada ao seller da saída."""
    from models import BasePreco, MLConexao, ShopeeToken

    base_nome = (obj.base or "").strip().upper()
    sub_base = (obj.sub_base or "").strip()
    if not base_nome or not sub_base or not (obj.ml_shipment_id or obj.shopee_order_sn):
        return None
    id_base = db.scalar(
        select(BasePreco.id_base)
        .where(BasePreco.sub_base == sub_base, func.upper(func.trim(BasePreco.base)) == base_nome)
        .limit(1)
    )
    if id_base is None:
        return None
    if obj.ml_shipment_id:
        nome = db.scalar(
            select(MLConexao.user_nickname_ml)
            .where(MLConexao.sub_base == sub_base, MLConexao.id_base == id_base)
            .order_by(MLConexao.criado_em.desc())
            .limit(1)
        )
    else:
        nome = db.scalar(
            select(ShopeeToken.shop_name)
            .where(ShopeeToken.sub_base == sub_base, ShopeeToken.id_base == id_base)
            .order_by(ShopeeToken.criado_em.desc())
            .limit(1)
        )
    return (nome or "").strip() or None


def _categoria_g_detalhe(db: Session, obj: Saida) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "categoria_g_atualizado_em": getattr(obj, "categoria_g_atualizado_em", None),
        "categoria_g_atualizado_por": None,
    }
    por_id = getattr(obj, "categoria_g_atualizado_por", None)
    if por_id is not None:
        autor = db.get(User, int(por_id))
        if autor is not None:
            out["categoria_g_atualizado_por"] = autor.username
    item = {"is_grande": bool(obj.is_grande), "categoria_g_id": obj.categoria_g_id}
    _enriquecer_categoria_g_items(db, sub_base=obj.sub_base, items=[item])
    out["categoria_g_id"] = item["categoria_g_id"]
    out["categoria_g_nome"] = item["categoria_g_nome"]
    return out


# ============================================================
# PATCH — ADICIONAR FOTO (append até 3)
# ============================================================

class SaidaFotoPatchBody(BaseModel):
    foto_url: str = Field(min_length=1)
    status: str = Field(pattern="^(entregue|ausente|devolucao|lancar_avulso)$")
    photo_id: Optional[str] = Field(default=None, max_length=80)
    validar_campos_obrigatorios: bool = True
    alterar_status: bool = True


def _normalize_foto_url_to_key(foto_url: str) -> str:
    """Se for URL completa, extrai object_key; senão retorna como está."""
    from upload_storage_utils import extract_object_key as _extract_key

    s = (foto_url or "").strip()
    if not s:
        return s
    try:
        return _extract_key(s)
    except ValueError:
        return s


@router.patch("/{id_saida}/foto")
def patch_saida_foto(
    id_saida: int,
    body: SaidaFotoPatchBody,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    x_client_action_id: Optional[str] = Header(None, alias="X-Client-Action-Id"),
):
    """Append tipado de foto por evento/tentativa; idempotente por photo_id/key."""
    client_action_id = norm_client_action_id(x_client_action_id)
    sub_base = current_user.sub_base
    if not sub_base:
        raise HTTPException(status_code=401, detail="Usuário inválido.")
    obj = _get_owned_saida(db, sub_base, id_saida)
    status_norm = normalizar_status_saida(obj.status)
    evento = (body.status or "").lower().strip()
    if evento == "devolucao":
        from models import Owner
        from devolucao_permissao import assert_user_pode_devolver

        owner = db.scalar(select(Owner).where(Owner.sub_base == sub_base))
        assert_user_pode_devolver(
            current_user,
            config_ligada=bool(owner and getattr(owner, "devolucao_sub_base_habilitada", False)),
        )
    else:
        _ensure_motoboy_owns_saida(current_user, obj)
    alterar_status = bool(body.alterar_status) and evento != "lancar_avulso"
    if _status_esta_finalizado(status_norm) and alterar_status:
        raise HTTPException(status_code=422, detail=_status_finalizado_detail(obj, status_norm))
    detail_row = db.scalar(
        select(SaidaDetail).where(SaidaDetail.id_saida == id_saida).order_by(SaidaDetail.id_detail.desc()).limit(1)
    )
    key = _normalize_foto_url_to_key(body.foto_url)
    if not key:
        raise HTTPException(status_code=422, detail="foto_url inválida.")

    validar_campos = bool(body.validar_campos_obrigatorios) and evento != "lancar_avulso"
    if evento == "entregue":
        status_canon = STATUS_ENTREGUE
    elif evento == "ausente":
        status_canon = STATUS_AUSENTE
    elif evento == "lancar_avulso":
        # Foto do lançamento não altera status da saída.
        status_canon = normalizar_status_saida(obj.status) or STATUS_SAIU_PARA_ENTREGA
        alterar_status = False
        validar_campos = False
    else:
        status_canon = STATUS_CANCELADO
    tentativa_atual = int(getattr(detail_row, "tentativa", None) or 1) if detail_row else 1
    photo_id = (body.photo_id or "").strip() or None
    current_items = parse_foto_items(detail_row.foto_url if detail_row else None)

    existing = find_foto_item(current_items, key=key, photo_id=photo_id)
    if existing:
        foto_urls = extract_foto_keys(serialize_foto_items(current_items))
        audit_entrega(
            "patch_foto_result",
            result="idempotent",
            id_saida=id_saida,
            user_id=getattr(current_user, "id", None),
            client_action_id=client_action_id,
            photo_id=photo_id,
            object_key=key,
            evento=evento,
            tentativa=tentativa_atual,
            alterar_status=alterar_status,
        )
        return {
            "ok": True,
            "idempotent": True,
            "foto_urls": foto_urls,
            "fotos": current_items,
        }

    if count_fotos_for_evento_tentativa(current_items, evento, tentativa_atual) >= MAX_FOTOS_POR_EVENTO_TENTATIVA:
        audit_entrega(
            "patch_foto_result",
            result="reject",
            code="MAX_FOTOS_EVENTO",
            id_saida=id_saida,
            user_id=getattr(current_user, "id", None),
            client_action_id=client_action_id,
            evento=evento,
            tentativa=tentativa_atual,
        )
        raise HTTPException(
            status_code=422,
            detail={
                "code": "MAX_FOTOS_EVENTO",
                "message": f"Máximo de {MAX_FOTOS_POR_EVENTO_TENTATIVA} fotos por evento e tentativa.",
            },
        )

    current_items.append(
        build_foto_item(
            key=key,
            evento=evento,
            tentativa=tentativa_atual,
            photo_id=photo_id,
        )
    )
    payload = serialize_foto_items(current_items)

    if detail_row:
        detail_row.foto_url = payload
        if alterar_status:
            detail_row.status = status_canon
    else:
        detail_row = SaidaDetail(
            id_saida=id_saida,
            id_entregador=getattr(obj, "motoboy_id", None) or 0,
            status=status_canon if alterar_status else (obj.status or status_canon),
            tentativa=tentativa_atual,
            foto_url=payload,
        )
        db.add(detail_row)

    if validar_campos and alterar_status and evento in ("entregue", "ausente"):
        contexto_validacao = "ENTREGUE" if status_canon == STATUS_ENTREGUE else "AUSENTE"
        faltantes = validate_campos_obrigatorios_conclusao(
            db,
            saida=obj,
            contexto=contexto_validacao,
            detail=detail_row,
            overrides={"foto_url": payload},
            role=int(getattr(current_user, "role", 0) or 0),
        )
        try:
            raise_if_campos_obrigatorios_faltando(faltantes)
        except HTTPException:
            audit_entrega(
                "patch_foto_result",
                result="reject",
                code="CAMPOS_OBRIGATORIOS_FALTANDO",
                id_saida=id_saida,
                user_id=getattr(current_user, "id", None),
                client_action_id=client_action_id,
                faltantes=faltantes,
            )
            raise

    if alterar_status and evento not in ("devolucao", "lancar_avulso"):
        status_anterior = obj.status
        obj.status = status_canon
        db.add(
            SaidaHistorico(
                id_saida=id_saida,
                evento=evento,
                status_anterior=status_anterior,
                status_novo=status_canon,
                user_id=current_user.id,
            )
        )
    db.commit()
    foto_urls = extract_foto_keys(payload)
    audit_entrega(
        "patch_foto_result",
        result="ok",
        id_saida=id_saida,
        user_id=getattr(current_user, "id", None),
        client_action_id=client_action_id,
        photo_id=photo_id,
        object_key=key,
        evento=evento,
        tentativa=tentativa_atual,
        foto_urls_count=len(foto_urls),
        alterar_status=alterar_status,
        status_saida=normalizar_status_saida(obj.status),
    )
    return {"ok": True, "idempotent": False, "foto_urls": foto_urls, "fotos": current_items}


@router.post("/{id_saida}/liberar-nova-tentativa")
def liberar_nova_tentativa(
    id_saida: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Operador/admin/root libera pedido bloqueado por limite de ausências."""
    role = getattr(current_user, "role", None)
    if role not in (0, 1, 2):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "FORBIDDEN",
                "message": "Apenas root, admin ou operador podem liberar nova tentativa.",
            },
        )
    sub_base = current_user.sub_base
    if not sub_base:
        raise HTTPException(status_code=401, detail="Usuário inválido.")
    obj = _get_owned_saida(db, sub_base, id_saida)
    bloqueio = snapshot_bloqueio_ausencias(db, obj.id_saida)
    if not bloqueio["bloqueado_ausencias"]:
        return {
            "ok": True,
            "id_saida": obj.id_saida,
            "ausencias_total": bloqueio["ausencias_total"],
            "bloqueado_ausencias": False,
            "message": "Pedido já estava liberado para nova tentativa.",
        }
    db.add(
        SaidaHistorico(
            id_saida=obj.id_saida,
            evento=EVENTO_LIBERACAO,
            status_anterior=obj.status,
            status_novo=obj.status,
            motoboy_id_anterior=obj.motoboy_id,
            motoboy_id_novo=obj.motoboy_id,
            user_id=current_user.id,
            payload=json.dumps({"ausencias_total": bloqueio["ausencias_total"]}, ensure_ascii=False),
        )
    )
    db.commit()
    logger.info(
        "liberacao_ausencias: id_saida=%s ausencias=%s user_id=%s",
        obj.id_saida,
        bloqueio["ausencias_total"],
        getattr(current_user, "id", None),
    )
    if obj.motoboy_id:
        try:
            from push_notification_service import send_to_motoboy

            codigo = (getattr(obj, "codigo", None) or "").strip() or str(obj.id_saida)
            send_to_motoboy(
                db,
                motoboy_id=int(obj.motoboy_id),
                sub_base=sub_base,
                tipo="liberacao_ausencia",
                title="Nova tentativa liberada",
                body=f"Pacote {codigo}: a base liberou uma nova tentativa de entrega.",
                data={"id_saida": obj.id_saida, "codigo": codigo},
                chave_dedupe=f"liberacao:{obj.id_saida}:{bloqueio['ausencias_total']}",
            )
            db.commit()
        except Exception:
            logger.exception(
                "push_liberacao_ausencia_failed id_saida=%s motoboy_id=%s",
                obj.id_saida,
                obj.motoboy_id,
            )
    return {
        "ok": True,
        "id_saida": obj.id_saida,
        "ausencias_total": 0,
        "bloqueado_ausencias": False,
        "message": "Nova tentativa liberada pela operação.",
    }


# ============================================================
# GET — HISTÓRICO DA SAÍDA
# ============================================================

@router.get("/{id_saida}/historico", response_model=list[SaidaHistoricoItemOut])
def get_saida_historico(
    id_saida: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Lista eventos do histórico da saída (saida_historico), ordenados por timestamp. Inclui usuario_nome quando há user_id."""
    sub_base = current_user.sub_base
    if not sub_base:
        raise HTTPException(status_code=401, detail="Usuário inválido.")
    _get_owned_saida(db, sub_base, id_saida)
    return listar_historico_saida(db, id_saida)


# ============================================================
# PATCH — ATUALIZAR SAÍDA
# ============================================================

@router.patch("/{id_saida}", response_model=SaidaOut)
def atualizar_saida(
    id_saida: int,
    payload: SaidaUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    sub_base = current_user.sub_base
    _validar_destino_exclusivo(payload.motoboy_id, payload.repasse_base_id)
    obj = _get_owned_saida(db, sub_base, id_saida)
    status_anterior = normalizar_status_saida(obj.status)
    if payload.reverter_cancelamento:
        restaurado = _resolver_status_para_reverter_cancelamento(
            db, obj, status_anterior, current_user
        )
        payload = payload.model_copy(update={"status": restaurado})
    _validar_alteracao_saida_finalizada(obj, status_anterior, payload, current_user)
    motoboy_anterior = obj.motoboy_id
    repasse_anterior = getattr(obj, "repasse_base_id", None)
    entregador_anterior = (obj.entregador or "").strip()
    payload_changed = {
        "status": False,
        "motoboy": False,
        "executor": False,
    }

    if payload.codigo is not None:
        novo = payload.codigo.strip()
        dup = db.scalar(
            select(Saida.id_saida).where(
                Saida.sub_base == sub_base,
                Saida.codigo == novo,
                Saida.id_saida != obj.id_saida
            )
        )
        if dup:
            raise HTTPException(409, f"Código '{novo}' já registrado.")
        obj.codigo = novo

    if payload.entregador_id is not None or (payload.entregador is not None and payload.entregador.strip()):
        try:
            entregador_id, entregador_nome = _resolve_entregador(
                db, sub_base,
                entregador_id=payload.entregador_id,
                entregador_nome=payload.entregador,
            )
            obj.entregador_id = entregador_id
            obj.entregador = entregador_nome
            if payload.repasse_base_id is None and getattr(obj, "repasse_base_id", None) is not None:
                obj.repasse_base_id = None
                if status_anterior == STATUS_ENVIADO_PARA_BASE:
                    obj.status = "saiu"
            payload_changed["executor"] = (
                payload_changed["executor"]
                or (entregador_nome or "").strip() != entregador_anterior
            )
        except HTTPException as e:
            # Se não encontrou entregador pelo nome mas a saída já tem entregador/motoboy,
            # manter o atual e aplicar só status/serviço/etc (evita falha ao editar só status ex.: cancelado)
            detail = e.detail if isinstance(e.detail, dict) else {}
            if e.status_code == 422 and detail.get("code") == "ENTREGADOR_NAO_ENCONTRADO":
                if (getattr(obj, "entregador_id", None) is not None) or (getattr(obj, "motoboy_id", None) is not None):
                    pass  # mantém entregador/motoboy atual
                else:
                    raise
            else:
                raise

    status_alvo = (
        normalizar_status_saida(payload.status)
        if payload.status is not None
        else None
    )
    cancelando = status_alvo == STATUS_CANCELADO
    if status_alvo in (STATUS_ENTREGUE, STATUS_AUSENTE, STATUS_EM_ROTA):
        exigir_confirmacao_saidas(db, sub_base=sub_base, saida_ids=[id_saida])
    reatribuicao_entregue = (
        status_anterior == STATUS_ENTREGUE
        and payload.motoboy_id is not None
        and int(payload.motoboy_id) != int(motoboy_anterior or 0)
        and not cancelando
    )
    # Reabrir tentativa (motoboy/status em rota) só quando NÃO estiver cancelando.
    # Cancelamento pela operação deve ser permitido mesmo com limite de ausências.
    reabre_ausente = (
        status_anterior == STATUS_AUSENTE
        and not cancelando
        and (
            payload.motoboy_id is not None
            or (
                status_alvo is not None
                and status_alvo in (STATUS_SAIU_PARA_ENTREGA, STATUS_EM_ROTA)
            )
        )
    )
    if reabre_ausente:
        raise_if_bloqueado_ausencias(db, obj.id_saida)
    from saida_transferencia_service import (
        eh_staff_role,
        obsolecer_pendencias_da_saida,
        tentar_gate_reatribuicao,
    )

    staff_atribuindo = eh_staff_role(getattr(current_user, "role", None))
    if reatribuicao_entregue:
        motoboy = _resolve_motoboy_for_subbase(db, sub_base, payload.motoboy_id)
        tentar_gate_reatribuicao(
            db,
            saida=obj,
            sub_base=sub_base,
            motoboy_destino_id=int(motoboy.id_motoboy),
            solicitante_user_id=getattr(current_user, "id", None),
            solicitante_motoboy_id=(
                None
                if staff_atribuindo
                else getattr(current_user, "motoboy_id", None)
            ),
            solicitante_role=getattr(current_user, "role", None),
        )
        # Gate não disparou: reatribuição imediata invalida pendência anterior.
        obsolecer_pendencias_da_saida(
            db, id_saida=id_saida, user_id=getattr(current_user, "id", None)
        )
        encerrar_item_da_operacao_anterior(
            db,
            sub_base=sub_base,
            motoboy_id=motoboy_anterior,
            id_saida=id_saida,
            motivo="REATRIBUIDO",
            user_id=getattr(current_user, "id", None),
        )
        obj.motoboy_id = motoboy.id_motoboy
        obj.repasse_base_id = None
        obj.entregador = payload.entregador or _get_motoboy_nome(db, motoboy)
        obj.entregador_id = None
        # Flag on: staff e motoboy entram em AGUARDANDO + sessão (push no Finalizar).
        fluxo_sessao_patch = fluxo_confirmacao_ativo(db, sub_base)
        if fluxo_sessao_patch:
            obj.status = STATUS_AGUARDANDO_CONFIRMACAO
        elif staff_atribuindo:
            obj.status = STATUS_SAIU_PARA_ENTREGA
        else:
            obj.status = STATUS_EM_ROTA
        obj.data_hora_entrega = None
        _aplicar_detail_reatribuicao_entregue(db, obj.id_saida, motoboy.id_motoboy, obj.status)
        if fluxo_sessao_patch:
            incluir_saida_na_sessao(
                db,
                saida=obj,
                sub_base=sub_base,
                motoboy_id=int(obj.motoboy_id),
                user_id=getattr(current_user, "id", None),
                flag_ja_validada=True,
            )
        payload_changed["motoboy"] = True
        payload_changed["executor"] = True
        payload_changed["status"] = True
    elif payload.motoboy_id is not None and not cancelando:
        motoboy = _resolve_motoboy_for_subbase(db, sub_base, payload.motoboy_id)
        trocou_motoboy = motoboy_anterior != motoboy.id_motoboy
        if trocou_motoboy:
            tentar_gate_reatribuicao(
                db,
                saida=obj,
                sub_base=sub_base,
                motoboy_destino_id=int(motoboy.id_motoboy),
                solicitante_user_id=getattr(current_user, "id", None),
                solicitante_motoboy_id=(
                    None
                    if staff_atribuindo
                    else getattr(current_user, "motoboy_id", None)
                ),
                solicitante_role=getattr(current_user, "role", None),
            )
            obsolecer_pendencias_da_saida(
                db, id_saida=id_saida, user_id=getattr(current_user, "id", None)
            )
            encerrar_item_da_operacao_anterior(
                db,
                sub_base=sub_base,
                motoboy_id=motoboy_anterior,
                id_saida=id_saida,
                motivo="REATRIBUIDO",
                user_id=getattr(current_user, "id", None),
            )
        obj.motoboy_id = motoboy.id_motoboy
        obj.repasse_base_id = None
        obj.entregador = payload.entregador or _get_motoboy_nome(db, motoboy)
        fluxo_sessao_patch = fluxo_confirmacao_ativo(db, sub_base)
        if trocou_motoboy and fluxo_sessao_patch:
            obj.status = STATUS_AGUARDANDO_CONFIRMACAO
            incluir_saida_na_sessao(
                db,
                saida=obj,
                sub_base=sub_base,
                motoboy_id=int(obj.motoboy_id),
                user_id=getattr(current_user, "id", None),
                flag_ja_validada=True,
            )
        else:
            obj.status = STATUS_SAIU_PARA_ENTREGA
        payload_changed["motoboy"] = (motoboy_anterior != obj.motoboy_id)
        payload_changed["executor"] = payload_changed["executor"] or payload_changed["motoboy"]
        payload_changed["status"] = True
    elif payload.repasse_base_id is not None and not cancelando:
        _exigir_staff_para_repasse(getattr(current_user, "role", None))
        owner_patch = db.scalar(select(Owner).where(Owner.sub_base == sub_base))
        base_repasse = _resolve_base_repasse(
            db, sub_base, owner_patch, int(payload.repasse_base_id)
        )
        mudou_destino = (
            repasse_anterior != int(base_repasse.id_base)
            or motoboy_anterior is not None
            or status_anterior != STATUS_ENVIADO_PARA_BASE
        )
        if mudou_destino:
            encerrar_item_da_operacao_anterior(
                db,
                sub_base=sub_base,
                motoboy_id=motoboy_anterior,
                id_saida=id_saida,
                motivo="REATRIBUIDO",
                user_id=getattr(current_user, "id", None),
            )
        obj.motoboy_id = None
        obj.entregador_id = None
        obj.entregador = None
        obj.repasse_base_id = int(base_repasse.id_base)
        obj.status = STATUS_ENVIADO_PARA_BASE
        payload_changed["motoboy"] = motoboy_anterior is not None
        payload_changed["executor"] = mudou_destino
        payload_changed["status"] = mudou_destino

    if payload.status is not None:
        novo_status = status_alvo if status_alvo is not None else normalizar_status_saida(payload.status)
        if novo_status in (STATUS_ENTREGUE, STATUS_AUSENTE):
            detail_row = db.scalar(
                select(SaidaDetail)
                .where(SaidaDetail.id_saida == id_saida)
                .order_by(SaidaDetail.id_detail.desc())
                .limit(1)
            )
            contexto_validacao = "ENTREGUE" if novo_status == STATUS_ENTREGUE else "AUSENTE"
            faltantes = validate_campos_obrigatorios_conclusao(
                db,
                saida=obj,
                contexto=contexto_validacao,
                detail=detail_row,
                role=int(getattr(current_user, "role", 0) or 0),
            )
            raise_if_campos_obrigatorios_faltando(faltantes)
        # Com motoboy, não persistir legado "saiu": a listagem mobile de pendentes
        # só reconhece SAIU_PARA_ENTREGA/EM_ROTA (e leitura defensiva de "saiu").
        from saida_operacional_pure import status_persistido_com_motoboy

        novo_status = status_persistido_com_motoboy(novo_status, motoboy_id=obj.motoboy_id)
        payload_changed["status"] = payload_changed["status"] or (novo_status != normalizar_status_saida(obj.status))
        obj.status = novo_status

    if (
        normalizar_status_saida(obj.status) == STATUS_ENVIADO_PARA_BASE
        and getattr(obj, "repasse_base_id", None) is None
    ):
        raise HTTPException(
            422,
            {
                "code": "BASE_REPASSE_OBRIGATORIA",
                "message": "Informe a base que entrega para manter o status Enviado para a base.",
            },
        )
    if (
        getattr(obj, "repasse_base_id", None) is not None
        and obj.motoboy_id is None
        and normalizar_status_saida(obj.status) in (
            "saiu",
            STATUS_SAIU_PARA_ENTREGA,
            STATUS_EM_ROTA,
            STATUS_AGUARDANDO_CONFIRMACAO_SAIDA,
        )
    ):
        raise HTTPException(
            422,
            {
                "code": "MOTOBOY_OBRIGATORIO",
                "message": "Selecione o motoboy para reatribuir o pedido enviado à base.",
            },
        )

    if (
        (not staff_atribuindo)
        and fluxo_confirmacao_ativo(db, sub_base)
        and obj.motoboy_id is not None
        and normalizar_status_saida(obj.status) in (STATUS_SAIU_PARA_ENTREGA, "saiu")
    ):
        ja_confirmada = normalizar_status_saida(status_anterior) in (
            STATUS_SAIU_PARA_ENTREGA,
            "saiu",
            STATUS_EM_ROTA,
            STATUS_ENTREGUE,
            STATUS_AUSENTE,
        )
        trocou_motoboy = motoboy_anterior != obj.motoboy_id
        if trocou_motoboy or not ja_confirmada:
            obj.status = STATUS_AGUARDANDO_CONFIRMACAO
            incluir_saida_na_sessao(
                db,
                saida=obj,
                sub_base=sub_base,
                motoboy_id=int(obj.motoboy_id),
                user_id=getattr(current_user, "id", None),
                flag_ja_validada=True,
            )
            payload_changed["status"] = True

    if payload.servico is not None:
        obj.servico = canonicalize_servico(payload.servico)

    if payload.base is not None:
        obj.base = payload.base.strip()

    if payload.is_grande is not None or "categoria_g_id" in payload.model_fields_set:
        role = getattr(current_user, "role", None)
        if role not in (0, 1, 2):
            raise HTTPException(
                403,
                "Apenas admin, root ou operador podem marcar ou desmarcar pacote como G (Grande).",
            )
        if "categoria_g_id" in payload.model_fields_set:
            nova_categoria = payload.categoria_g_id
        elif payload.is_grande:
            nova_categoria = obj.categoria_g_id or garantir_categoria_padrao(db, sub_base).id
        else:
            nova_categoria = None
        if nova_categoria != obj.categoria_g_id or bool(nova_categoria) != bool(obj.is_grande):
            aplicar_categoria_saida(db, obj, sub_base, nova_categoria)
            obj.categoria_g_atualizado_em = datetime.now()
            obj.categoria_g_atualizado_por = getattr(current_user, "id", None)

    status_novo = normalizar_status_saida(obj.status)
    status_mudou = status_novo != status_anterior
    motoboy_novo = obj.motoboy_id
    executor_mudou = payload_changed["executor"] or ((obj.entregador or "").strip() != entregador_anterior)
    if status_mudou:
        _aplicar_cobranca_por_status_cancelamento(
            db, obj.id_saida, status_anterior, status_novo
        )
    if cancelando:
        from saida_transferencia_service import obsolecer_pendencias_da_saida

        obsolecer_pendencias_da_saida(
            db, id_saida=id_saida, user_id=getattr(current_user, "id", None)
        )
        encerrar_item_da_operacao_anterior(
            db,
            sub_base=sub_base,
            motoboy_id=motoboy_anterior,
            id_saida=id_saida,
            motivo="CANCELADO",
            user_id=getattr(current_user, "id", None),
        )
    elif status_mudou and status_novo in (STATUS_ENTREGUE, STATUS_AUSENTE):
        from saida_transferencia_service import obsolecer_pendencias_da_saida

        obsolecer_pendencias_da_saida(
            db, id_saida=id_saida, user_id=getattr(current_user, "id", None)
        )
    evento_historico = None
    if status_mudou:
        evento_historico = _evento_status_manual(status_novo)
    if executor_mudou and evento_historico not in {"cancelado", "entregue", "ausente"}:
        evento_historico = "reatribuido"
    enviou_para_base = (
        payload.repasse_base_id is not None
        and not cancelando
        and getattr(obj, "repasse_base_id", None) is not None
        and (status_mudou or executor_mudou)
    )
    if enviou_para_base:
        evento_historico = "enviado_para_base"

    if evento_historico:
        hist_payload = None
        if evento_historico == "ausente":
            detail_hist = db.scalar(
                select(SaidaDetail)
                .where(SaidaDetail.id_saida == obj.id_saida)
                .order_by(SaidaDetail.id_detail.desc())
                .limit(1)
            )
            hist_payload = build_ausencia_historico_payload(
                motivo=getattr(detail_hist, "motivo_ocorrencia", None) if detail_hist else None,
                observacao=getattr(detail_hist, "observacao_ocorrencia", None) if detail_hist else None,
                tentativa=getattr(detail_hist, "tentativa", None) if detail_hist else None,
            )
        elif evento_historico == "enviado_para_base":
            hist_payload = json.dumps(
                {
                    "repasse_base_id": int(obj.repasse_base_id),
                    "base": _nome_base_repasse(db, obj.repasse_base_id),
                },
                ensure_ascii=False,
            )
        db.add(
            SaidaHistorico(
                id_saida=obj.id_saida,
                evento=evento_historico,
                status_anterior=status_anterior,
                status_novo=status_novo,
                motoboy_id_anterior=motoboy_anterior,
                motoboy_id_novo=motoboy_novo,
                user_id=current_user.id,
                payload=hist_payload,
            )
        )

    avisos_rota = {"saiu": False, "entrou": False}
    if cancelando or (motoboy_anterior != motoboy_novo):
        avisos_rota = _avisar_carga_rota_se_aplicavel(
            db,
            sub_base=sub_base,
            id_saida=id_saida,
            codigo=getattr(obj, "codigo", None),
            motoboy_anterior_id=motoboy_anterior,
            motoboy_novo_id=None if cancelando else motoboy_novo,
            current_user=current_user,
            status_anterior=status_anterior,
        )

    try:
        db.commit()
        db.refresh(obj)
    except Exception:
        db.rollback()
        raise HTTPException(500, "Erro ao atualizar saída.")

    if payload_changed.get("motoboy") and obj.motoboy_id and not avisos_rota.get("entrou"):
        _enqueue_atribuicao_push_externa(
            db,
            current_user=current_user,
            sub_base=sub_base,
            motoboy_id=obj.motoboy_id,
            codigo=obj.codigo,
            id_saida=id_saida,
            saida=obj,
            motoboy_origem_id=motoboy_anterior,
        )

    invalidate_listar_cache(sub_base)
    out = SaidaOut.model_validate(obj)
    nome_repasse = _nome_base_repasse(db, getattr(obj, "repasse_base_id", None))
    if nome_repasse:
        out.repasse_base_nome = nome_repasse
        if not out.entregador:
            out.entregador = nome_repasse
    return out


# ============================================================
# DELETE — EXCLUIR SAÍDA
# ============================================================

@router.delete("/{id_saida}", status_code=204)
def deletar_saida(
    id_saida: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    sub_base = current_user.sub_base
    obj = _get_owned_saida(db, sub_base, id_saida)

    _check_delete_window_or_409(obj.timestamp)

    try:
        anterior = obj.motoboy_id
        codigo = getattr(obj, "codigo", None)
        encerrar_item_da_operacao_anterior(
            db,
            sub_base=sub_base,
            motoboy_id=obj.motoboy_id,
            id_saida=id_saida,
            motivo="DESATRIBUIDO",
            user_id=getattr(current_user, "id", None),
        )
        _avisar_carga_rota_se_aplicavel(
            db,
            sub_base=sub_base,
            id_saida=id_saida,
            codigo=codigo,
            motoboy_anterior_id=anterior,
            motoboy_novo_id=None,
            current_user=current_user,
            status_anterior=getattr(obj, "status", None),
        )
        db.delete(obj)
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(500, "Erro ao deletar saída.")

    invalidate_listar_cache(sub_base)
    return


# ============================================================
# PRD-013 — cancelar transferência pendente (staff ou solicitante)
# ============================================================
@router.post("/transferencias/{transferencia_id}/cancelar")
def cancelar_transferencia_saida(
    transferencia_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from saida_transferencia_service import cancelar_transferencia

    try:
        role_int = int(getattr(current_user, "role", -1))
    except (TypeError, ValueError):
        role_int = -1
    is_staff = role_int != 4
    return cancelar_transferencia(
        db,
        transferencia_id=transferencia_id,
        sub_base=current_user.sub_base or "",
        user=current_user,
        is_staff=is_staff,
    )
