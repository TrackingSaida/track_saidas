"""
Rotas do App Motoboy (mobile).
Prefixo: /mobile
Requer JWT de motoboy (role=4, motoboy_id no token).
"""
from __future__ import annotations

import json
import logging
import math
from datetime import datetime, date, timedelta
from decimal import Decimal
from typing import Optional, List, Dict, Tuple, Literal, Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, func, exists, or_, and_
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

from saida_historico_service import (
    EntregaHistoricoItemOut,
    build_ausencia_historico_payload,
    listar_historico_saida,
    projetar_historico_mobile,
)
from db import get_db
from db_utils import db_rollback_safe, run_db_query_with_retry
from auth import (
    get_current_user,
    ensure_motoboy_session,
)
from saida_prerequisito import avaliar_prerequisito_saida
from active_route_sync import (
    get_active_route_delivery_ids,
    refresh_active_route_if_stale,
    sync_active_route_after_delivery_update,
    encerrar_item_da_operacao_anterior,
)
from geocode_utils import (
    geocode_address_strict,
    haversine_m,
    RoutePoint,
    StartPoint,
)
from models import (
    User,
    Saida,
    SaidaDetail,
    Motoboy,
    MotoboySubBase,
    MotivoAusencia,
    SaidaHistorico,
    RotasMotoboy,
    Owner,
    OwnerCobrancaItem,
    EntregadorFechamento,
    SaidaSessaoItem,
    BasePreco,
)
from saida_sessao_service import (
    STATUS_AGUARDANDO_CONFIRMACAO,
    buscar_confirmacao_idempotente,
    campos_sessao_leitura,
    confirmar_sessoes_motoboy,
    exigir_confirmacao_saidas,
    fluxo_confirmacao_ativo,
    finalizar_sessao,
    incluir_saida_na_sessao,
    obter_sessao_aberta,
    sessoes_pendentes_motoboy,
)
from saidas_routes import (
    STATUS_SAIU_PARA_ENTREGA,
    STATUS_EM_ROTA,
    STATUS_ENTREGUE,
    STATUS_AUSENTE,
    STATUS_CANCELADO,
    STATUS_ENCERRADO_SISTEMA,
    STATUS_NA_BASE,
    _check_delete_window_or_409,
    _should_store_qr_payload_raw,
    normalizar_status_saida,
    _get_motoboy_nome,
    _status_esta_finalizado,
    _status_finalizado_detail,
)

from saida_operacional_pure import (
    STATUS_PENDENTE_MOBILE as _STATUS_PENDENTE_MOBILE,
    STATUS_PODE_INICIAR_ROTA as _STATUS_PODE_INICIAR_ROTA,
)

# Pendentes / iniciar rota: canônico + legado "saiu" (reatribuição/web ainda pode gravar).
# Não inclui AGUARDANDO_CONFIRMACAO_SAIDA (fluxo de sessão separado).
_STATUS_INICIAR_ROTA = _STATUS_PENDENTE_MOBILE
from qr_payload_utils import (
    apply_qr_payload_if_needed,
    has_usable_qr_etiqueta,
    needs_qr_update,
    qr_flags_for_response,
    should_store_qr_payload_raw,
)
from ausencia_bloqueio_service import raise_if_bloqueado_ausencias, snapshot_bloqueio_ausencias
from leitura_manual_auth import (
    ensure_lancar_avulso_allowed,
    ensure_manual_code_entry_allowed,
    raise_if_selecao_sem_registro,
)
from upload_storage_utils import extract_foto_keys, parse_foto_items, tem_foto_evento_apos
from codigo_normalizer import (
    normalize_codigo,
    canonicalize_servico,
    is_qr_like_scan_payload,
)
from entregador_routes import resolver_precos_motoboy
from extrato_valor_utils import situacao_fechamento_periodo, valor_extrato_por_filtro
from route_api_status import (
    API_STATUS_EM_ENTREGA,
    build_rotas_ativa_out,
    map_rota_to_api_status,
)
from saida_operacional_utils import (
    carregar_contexto_operacional,
    carregar_marcos_operacionais_fechamento,
    deve_excluir_saida_operacional,
    janela_timestamp_periodo,
    timestamp_operacional_marcos,
    timestamp_operacional_saida,
)
from saida_operacional_pure import contar_pendentes_atraso_operacional
from log_leitura_service import registrar_log_leitura_critico
from pedido_campos_obrigatorios_service import (
    validate_campos_obrigatorios_conclusao,
    raise_if_campos_obrigatorios_faltando,
    format_bloqueio_motivo,
    resolve_campos_obrigatorios_ativos,
    build_campos_cache_for_sub_base,
    resolve_campos_obrigatorios_from_cache,
)
from entrega_audit_log import audit_entrega, norm_client_action_id

router = APIRouter(prefix="/mobile", tags=["Mobile - Entregas"])
OPERACAO_TZ = ZoneInfo("America/Sao_Paulo")


def _hoje_operacional() -> date:
    return datetime.now(OPERACAO_TZ).date()


# ============================================================
# Dep: usuário deve ser motoboy (role=4, motoboy_id no token)
# ============================================================
def get_current_motoboy(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    return ensure_motoboy_session(db, user)


def _role_int(user: User) -> int:
    try:
        return int(getattr(user, "role", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _is_staff_entrega_role(role: int) -> bool:
    """Root/admin/operador podem dar baixa/assumir no mobile (sem ser motoboy)."""
    return role in (0, 1, 2)


def get_current_entrega_actor(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    """Motoboy (4) ou staff (0–2) com Motoboy operacional anexado em user.motoboy_id."""
    from motoboy_operacional_service import attach_motoboy_operacional_to_user

    role = _role_int(user)
    if role == 4:
        return ensure_motoboy_session(db, user)
    if _is_staff_entrega_role(role):
        if not (getattr(user, "sub_base", None) or "").strip():
            raise HTTPException(status_code=403, detail="Sub-base não definida.")
        attach_motoboy_operacional_to_user(db, user)
        return user
    raise HTTPException(
        status_code=403,
        detail="Acesso restrito a entregadores ou operação (root/admin/operador).",
    )


def get_current_entrega_actor_optional_operacional(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    """Como get_current_entrega_actor, mas staff sem operacional não falha (só detalhe/scan prep)."""
    from motoboy_operacional_service import resolve_motoboy_operacional

    role = _role_int(user)
    if role == 4:
        return ensure_motoboy_session(db, user)
    if _is_staff_entrega_role(role):
        if not (getattr(user, "sub_base", None) or "").strip():
            raise HTTPException(status_code=403, detail="Sub-base não definida.")
        mb = resolve_motoboy_operacional(db, user)
        if mb is not None and bool(getattr(mb, "ativo", True)):
            user.motoboy_id = int(mb.id_motoboy)
        return user
    raise HTTPException(
        status_code=403,
        detail="Acesso restrito a entregadores ou operação (root/admin/operador).",
    )


def get_current_mobile_scan_user(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    """Permite scan no mobile para motoboy e staff (admin/operação)."""
    role = int(getattr(user, "role", 0) or 0)
    if role not in (0, 1, 2, 3, 4):
        raise HTTPException(status_code=403, detail="Perfil sem acesso ao scan mobile.")
    if role == 4:
        return ensure_motoboy_session(db, user)
    return user


# ============================================================
# Schemas
# ============================================================
class EntregaListItem(BaseModel):
    id_saida: int
    codigo: Optional[str]
    codigo_exibicao: Optional[str] = None  # rótulo amigável do avulso (campos de identificação)
    status: str
    exibicao: str  # "Pendente" | "Entregue" | "Ocorrência"
    servico: Optional[str] = None  # Shopee | Mercado Livre | Flex | Avulso
    cliente: Optional[str] = None
    bairro: Optional[str] = None
    endereco: Optional[str] = None
    numero: Optional[str] = None  # dest_numero (para agrupamento CEP+número)
    cep: Optional[str] = None  # dest_cep (para agrupamento CEP+número)
    cidade: Optional[str] = None
    estado: Optional[str] = None
    contato: Optional[str] = None
    data: Optional[date] = None
    data_hora_cadastro: Optional[datetime] = None
    data_operacional: Optional[date] = None
    data_hora_operacional: Optional[datetime] = None
    data_hora_entrega: Optional[datetime] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    endereco_formatado: Optional[str] = None
    endereco_origem: Optional[str] = None  # manual | ocr | voz | suggestion | autocomplete | mapa | google_places
    coord_precision: Optional[str] = None  # rooftop | street | approx
    geocode_source: Optional[str] = None
    geocode_score: Optional[float] = None
    geocoded_at: Optional[datetime] = None
    possui_endereco: bool = False
    tentativa: Optional[int] = None  # 1 = primeira; >= 2 exibe "Xª tentativa"
    tem_comprovante: bool = False
    tem_qr_etiqueta: bool = False  # qr_payload_raw utilizável para etiqueta ML
    ausencias_total: int = 0
    bloqueado_ausencias: bool = False
    tipo_recebedor: Optional[str] = None
    nome_recebedor: Optional[str] = None
    tipo_documento: Optional[str] = None
    numero_documento: Optional[str] = None
    observacao_entrega: Optional[str] = None
    observacao_ocorrencia: Optional[str] = None
    motivo_ocorrencia: Optional[str] = None
    complemento: Optional[str] = None
    data_hora_ocorrencia: Optional[datetime] = None
    campos_obrigatorios: List[str] = Field(default_factory=list)
    campos_obrigatorios_entregue: List[str] = Field(default_factory=list)
    campos_obrigatorios_ausente: List[str] = Field(default_factory=list)


class ScanBody(BaseModel):
    codigo: str = Field(min_length=1)
    origem: str = "camera"  # camera | manual | selecao


class ConfirmarSaidaSessoesBody(BaseModel):
    sessao_ids: List[int] = Field(default_factory=list)
    ids_removidos: List[int] = Field(default_factory=list)
    chave_idempotente: Optional[str] = Field(default=None, max_length=120)


class ConfirmarNovaSaidaMesmoEntregadorBody(BaseModel):
    origem: str = "mobile"


class AusenteBody(BaseModel):
    motivo_id: int
    observacao: Optional[str] = None


class EntregueBody(BaseModel):
    tipo_recebedor: Optional[str] = None
    nome_recebedor: Optional[str] = None
    tipo_documento: Optional[str] = None
    numero_documento: Optional[str] = None
    observacao_entrega: Optional[str] = None


class FinalizarLoteBody(BaseModel):
    ids: List[int] = Field(min_length=1, max_length=100)
    acao: Literal["entregue", "ausente"]
    motivo_id: Optional[int] = None
    observacao: Optional[str] = None


class FinalizarLoteItemOut(BaseModel):
    id_saida: int
    status: str


class FinalizarLoteBloqueadoOut(BaseModel):
    id_saida: int
    codigo: Optional[str] = None
    motivo: str


class FinalizarLoteObsoletoOut(BaseModel):
    id_saida: int
    reason: Literal["CANCELADO", "DESATRIBUIDO", "REATRIBUIDO"]
    code: str = "ACAO_PEDIDO_OBSOLETA"
    message: str = (
        "Este pedido foi removido da sua carga e não precisa mais ser sincronizado."
    )


class FinalizarLoteErroOut(BaseModel):
    id_saida: int
    mensagem: str


class RotaSyncOut(BaseModel):
    in_active_route: bool = False
    rota_finalizada: bool = False
    rota_id: Optional[str] = None
    parada_atual: Optional[int] = None
    ordem: Optional[List[int]] = None


class FinalizarLoteResponse(BaseModel):
    finalizados: List[FinalizarLoteItemOut]
    bloqueados: List[FinalizarLoteBloqueadoOut]
    erros: List[FinalizarLoteErroOut]
    obsoletos: List[FinalizarLoteObsoletoOut] = Field(default_factory=list)
    rota_sync: Optional[RotaSyncOut] = None


class EnderecoBody(BaseModel):
    destinatario: str = Field(min_length=1)
    rua: str = Field(min_length=1)
    numero: str = Field(min_length=1)
    complemento: Optional[str] = None
    bairro: str = Field(min_length=1)
    cidade: str = Field(min_length=1)
    estado: str = Field(min_length=1)
    cep: str = Field(min_length=8)
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    origem: str = "manual"  # manual | ocr | voz | suggestion | autocomplete | mapa | google_places
    coord_precision: Optional[str] = None  # rooftop | street | approx
    geocode_source: Optional[str] = None
    geocode_score: Optional[float] = None
    bairro_informado: Optional[str] = None
    address_events: Optional[List[str]] = None


class EnderecoSugestoesHints(BaseModel):
    rua: Optional[str] = None
    numero: Optional[str] = None
    bairro: Optional[str] = None
    cidade: Optional[str] = None
    estado: Optional[str] = None
    cep: Optional[str] = None


class EnderecoSugestoesBody(BaseModel):
    query: str = Field(min_length=3)
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    hints: Optional[EnderecoSugestoesHints] = None
    limit: int = Field(default=8, ge=1, le=15)
    session_token: Optional[str] = None
    allow_google_fallback: bool = False
    google_fallback_reason: Optional[str] = None  # user_requested | timeout | auto | no_results


class EnderecoSugestaoOut(BaseModel):
    label: str
    rua: str
    numero: str = ""
    bairro: str = ""
    cidade: str = ""
    estado: str = ""
    cep: str = ""
    latitude: float
    longitude: float
    score: int
    confidence: float = 0.0
    source: str
    distance_km: Optional[float] = None
    distance_meters: Optional[int] = None
    badge: Optional[str] = None
    already_used: bool = False
    main_text: Optional[str] = None
    secondary_text: Optional[str] = None
    place_id: Optional[str] = None
    requires_place_details: bool = False


class EnderecoSugestoesResponse(BaseModel):
    suggestions: List[EnderecoSugestaoOut]
    did_you_mean: Optional[dict] = None
    used_google: bool = False


class PlaceDetailsBody(BaseModel):
    place_id: str = Field(min_length=1)
    session_token: Optional[str] = None
    query: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    hints: Optional[EnderecoSugestoesHints] = None


class PlaceDetailsResponse(BaseModel):
    suggestion: Optional[EnderecoSugestaoOut] = None


class IniciarRotaBody(BaseModel):
    delivery_ids: Optional[List[int]] = None  # se enviado, só esses id_saida vão para EM_ROTA


class MotivoAusenciaOut(BaseModel):
    id: int
    descricao: str


class RoutePointBody(BaseModel):
    latitude: float
    longitude: float


class RotasPriorityBody(BaseModel):
    type: str  # service | delivery
    value: Optional[str] = None  # Shopee | Flex | Avulso
    id_saida: Optional[int] = None


class RotasOtimizarBody(BaseModel):
    delivery_ids: List[int] = Field(..., min_length=1, max_length=100)
    start: Optional[RoutePointBody] = None
    end: Optional[RoutePointBody] = None
    priority: Optional[RotasPriorityBody] = None


class RotasOtimizarOut(BaseModel):
    ordem: List[int]
    modo: str
    sem_coordenadas: List[int]
    distancia_total_m: Optional[int] = None
    duracao_total_s: Optional[int] = None
    optimization_mode: Optional[str] = None
    geometry_provider: Optional[str] = None
    geometry_status: Optional[str] = None
    route_revision: Optional[int] = None
    polyline_encoded: Optional[str] = None
    polyline_coords: Optional[List[dict]] = None
    rota_id: Optional[str] = None


class RotasIniciarBody(BaseModel):
    ordem: List[int] = Field(..., min_length=1)


class RotasIniciarOut(BaseModel):
    rota_id: str


class RotasAvancarOut(BaseModel):
    parada_atual: int


class TransferenciaPendenteResumo(BaseModel):
    transferencia_id: int
    id_saida: int
    codigo: Optional[str] = None
    rota_id: Optional[str] = None
    motoboy_destino_id: Optional[int] = None
    motoboy_destino_nome: Optional[str] = None
    motoboy_origem_id: Optional[int] = None
    motoboy_origem_nome: Optional[str] = None
    criada_em: Optional[str] = None


class RotasAtivaOut(BaseModel):
    status: str = "sem_rota"
    rota_id: Optional[str] = None
    ordem: List[int] = Field(default_factory=list)
    parada_atual: int = 0
    data: Optional[str] = None
    sub_base: Optional[str] = None
    entregador_id: Optional[int] = None
    sequencia_preservada: bool = True
    started_at: Optional[str] = None
    updated_at: Optional[str] = None
    optimization_mode: Optional[str] = None
    geometry_provider: Optional[str] = None
    geometry_status: Optional[str] = None
    route_revision: Optional[int] = None
    polyline_encoded: Optional[str] = None
    polyline_coords: Optional[List[dict]] = None
    distancia_total_m: Optional[int] = None
    duracao_total_s: Optional[int] = None
    transferencias_pendentes: List[TransferenciaPendenteResumo] = Field(default_factory=list)


class RotasOrdemBody(BaseModel):
    ordem: List[int] = Field(..., min_length=1)


class RotasOrdemOut(BaseModel):
    ordem: List[int]
    parada_atual: int
    route_revision: Optional[int] = None
    geometry_status: Optional[str] = None


class RotasGeometryRefreshOut(BaseModel):
    ok: bool
    route_revision: int
    geometry_status: str
    geometry_provider: Optional[str] = None
    polyline_encoded: Optional[str] = None
    polyline_coords: Optional[List[dict]] = None
    distancia_total_m: Optional[int] = None
    duracao_total_s: Optional[int] = None
    discarded: bool = False
    message: Optional[str] = None


class RotasResumoOut(BaseModel):
    rota_id: int
    paradas: int
    pedidos: int
    entregues: int
    ausentes: int
    pendentes: int
    valor_total: Decimal


class ExtratoDiaItem(BaseModel):
    data: str
    total_pacotes_associados: int
    total_pacotes_filtrados: int
    valor_dia: Decimal
    valor_feitos: Decimal = Decimal("0.00")
    valor_cancelados: Decimal = Decimal("0.00")
    itens: List["ExtratoPedidoItem"]
    itens_cancelados: List["ExtratoPedidoItem"] = Field(default_factory=list)


class ExtratoPedidoItem(BaseModel):
    id_saida: int
    codigo: Optional[str]
    codigo_exibicao: Optional[str] = None
    status: str
    exibicao: str
    servico: str
    valor: Decimal = Decimal("0.00")


class ExtratoFinanceiroOut(BaseModel):
    periodo_inicio: str
    periodo_fim: str
    status_filtro: str
    valor_a_receber: Decimal
    valor_feitos: Decimal = Decimal("0.00")
    valor_cancelados: Decimal = Decimal("0.00")
    total_pacotes_associados: int
    total_pacotes_filtrados: int
    total_cancelados: int
    resumo_por_servico: Dict[str, int]
    dias: List[ExtratoDiaItem]
    itens_cancelados: List[ExtratoPedidoItem] = Field(default_factory=list)
    situacao_fechamento: str = "sem_fechamento"


# ============================================================
# Helpers
# ============================================================
def _status_exibicao(status: Optional[str]) -> str:
    if not status:
        return "Pendente"
    s_norm = normalizar_status_saida(status)
    if s_norm in _STATUS_PENDENTE_MOBILE or s_norm.strip().upper() == "SAIU":
        return "Pendente"
    s = s_norm.strip().upper()
    if s == STATUS_ENTREGUE:
        return "Entregue"
    if s == STATUS_AUSENTE:
        return "Ocorrência"
    if s == STATUS_CANCELADO:
        return "Cancelado"
    if s == STATUS_ENCERRADO_SISTEMA:
        return "Encerrado"
    return status or "Pendente"


def _get_saida_for_motoboy(db: Session, id_saida: int, motoboy_id: int, sub_base: str) -> Saida:
    obj = db.get(Saida, id_saida)
    if not obj or obj.sub_base != sub_base:
        raise HTTPException(status_code=404, detail="Entrega não encontrada.")
    from saida_operacional_pure import (
        MENSAGEM_ACAO_PEDIDO_OBSOLETA,
        classificar_acao_obsoleta,
    )

    reason = classificar_acao_obsoleta(
        status=obj.status,
        motoboy_id=obj.motoboy_id,
        ator_motoboy_id=motoboy_id,
    )
    dono = obj.motoboy_id is not None and int(obj.motoboy_id) == int(motoboy_id)
    fluxo = fluxo_confirmacao_ativo(db, sub_base)
    if reason and (not dono or (fluxo and reason == "CANCELADO")):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "ACAO_PEDIDO_OBSOLETA",
                "reason": reason,
                "id_saida": int(id_saida),
                "message": MENSAGEM_ACAO_PEDIDO_OBSOLETA,
            },
        )
    return obj


def _get_saida_for_actor(db: Session, id_saida: int, user: User) -> Saida:
    """Titular = user.motoboy_id (motoboy ou Motoboy operacional do staff)."""
    sub_base = (getattr(user, "sub_base", None) or "").strip()
    try:
        mid = int(getattr(user, "motoboy_id", 0) or 0)
    except (TypeError, ValueError):
        mid = 0
    if mid <= 0:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "SEM_MOTOBOY_OPERACIONAL",
                "message": "Perfil Motoboy operacional necessário para baixa.",
            },
        )
    return _get_saida_for_motoboy(db, id_saida, mid, sub_base)


def _id_entregador_credito(user: User) -> int:
    """Crédito de fechamento: motoboy ou Motoboy operacional do staff."""
    try:
        return int(getattr(user, "motoboy_id", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _get_detail_for_saida(db: Session, id_saida: int) -> Optional[SaidaDetail]:
    return db.scalar(
        select(SaidaDetail)
        .where(SaidaDetail.id_saida == id_saida)
        .order_by(SaidaDetail.id_detail.desc())
        .limit(1)
    )


# Evita IN gigante (milhares de ids) que derruba SSL/proxy do Postgres gerenciado.
_DETAILS_IN_CHUNK = 400


def _carregar_details_por_saida_ids(db: Session, saida_ids: List[int]) -> Dict[int, SaidaDetail]:
    ids = sorted({int(i) for i in saida_ids if i is not None})
    if not ids:
        return {}
    out: Dict[int, SaidaDetail] = {}

    def _load_chunk(chunk: List[int]) -> None:
        latest_ids_subq = (
            select(
                SaidaDetail.id_saida.label("id_saida"),
                func.max(SaidaDetail.id_detail).label("max_id_detail"),
            )
            .where(SaidaDetail.id_saida.in_(chunk))
            .group_by(SaidaDetail.id_saida)
            .subquery()
        )
        rows = db.execute(
            select(SaidaDetail)
            .join(latest_ids_subq, SaidaDetail.id_detail == latest_ids_subq.c.max_id_detail)
            .order_by(SaidaDetail.id_saida.asc())
        ).scalars().all()
        for d in rows:
            sid = int(d.id_saida)
            if sid not in out:
                out[sid] = d

    for i in range(0, len(ids), _DETAILS_IN_CHUNK):
        chunk = ids[i : i + _DETAILS_IN_CHUNK]
        run_db_query_with_retry(db, lambda c=chunk: _load_chunk(c))
    return out


def _servico_tipo(serv: Optional[str]) -> str:
    """Retorna Shopee | Flex | Avulso para exibição."""
    s = (serv or "").strip().lower()
    if "shopee" in s:
        return "Shopee"
    if "mercado" in s or "ml" in s or "flex" in s:
        return "Flex"
    return "Avulso"


def _possui_endereco(detail: Optional[SaidaDetail]) -> bool:
    if not detail:
        return False
    if detail.endereco_formatado and detail.endereco_formatado.strip():
        return True
    return bool((detail.dest_rua or "").strip() and (detail.dest_numero or "").strip())


def _carregar_data_hora_ocorrencia_map(db: Session, ids: List[int]) -> Dict[int, datetime]:
    uniq = sorted({int(i) for i in ids if i is not None})
    if not uniq:
        return {}
    out: Dict[int, datetime] = {}

    def _load_chunk(chunk: List[int]) -> None:
        rows = db.execute(
            select(SaidaHistorico.id_saida, func.max(SaidaHistorico.timestamp)).where(
                SaidaHistorico.id_saida.in_(chunk),
                SaidaHistorico.evento.in_(("ausente", "entregue", "cancelado")),
            ).group_by(SaidaHistorico.id_saida)
        ).all()
        for r in rows:
            out[int(r[0])] = r[1]

    for i in range(0, len(uniq), _DETAILS_IN_CHUNK):
        chunk = uniq[i : i + _DETAILS_IN_CHUNK]
        run_db_query_with_retry(db, lambda c=chunk: _load_chunk(c))
    return out


def _enrich_datas_detalhe(db: Session, s: Saida, item: dict) -> None:
    ctx_map = carregar_contexto_operacional(db, [s.id_saida])
    ctx = ctx_map.get(s.id_saida)
    ts_op = timestamp_operacional_saida(ctx, s.timestamp)
    item["data_hora_cadastro"] = s.timestamp
    item["data_operacional"] = _ctx_data_operacional_saida(db, s)
    item["data_hora_operacional"] = ts_op


def _apply_campos_obrigatorios_to_item(
    item: dict,
    s: Saida,
    *,
    db: Optional[Session] = None,
    campos_cache: Optional[Dict[tuple, List[str]]] = None,
) -> None:
    """Preenche campos_obrigatorios_* no item a partir da config da sub_base/serviço."""
    sub_base = (getattr(s, "sub_base", None) or "").strip()
    if not sub_base:
        return
    if campos_cache is not None:
        campos_entregue = resolve_campos_obrigatorios_from_cache(
            cache=campos_cache,
            servico=s.servico,
            contexto="ENTREGUE",
        )
        campos_ausente = resolve_campos_obrigatorios_from_cache(
            cache=campos_cache,
            servico=s.servico,
            contexto="AUSENTE",
        )
    elif db is not None:
        campos_entregue = resolve_campos_obrigatorios_ativos(
            db,
            sub_base=sub_base,
            servico=s.servico,
            contexto="ENTREGUE",
        )
        campos_ausente = resolve_campos_obrigatorios_ativos(
            db,
            sub_base=sub_base,
            servico=s.servico,
            contexto="AUSENTE",
        )
    else:
        return
    item["campos_obrigatorios"] = sorted(set((campos_entregue or []) + (campos_ausente or [])))
    item["campos_obrigatorios_entregue"] = campos_entregue or []
    item["campos_obrigatorios_ausente"] = campos_ausente or []


def _saida_to_item(
    s: Saida,
    detail: Optional[SaidaDetail],
    *,
    data_hora_ocorrencia: Optional[datetime] = None,
    db: Optional[Session] = None,
    campos_cache: Optional[Dict[tuple, List[str]]] = None,
) -> dict:
    endereco = None
    if detail and (detail.dest_rua or detail.dest_numero):
        parts = [p for p in [detail.dest_rua, detail.dest_numero, detail.dest_complemento] if p]
        endereco = ", ".join(parts) if parts else None
    lat = float(detail.latitude) if detail and detail.latitude is not None else None
    lon = float(detail.longitude) if detail and detail.longitude is not None else None
    tem_comprovante = bool(extract_foto_keys(detail.foto_url if detail else None))
    ausencias_total = 0
    bloqueado_ausencias = False
    if db is not None and normalizar_status_saida(s.status) == STATUS_AUSENTE:
        snap = snapshot_bloqueio_ausencias(db, s.id_saida)
        ausencias_total = int(snap["ausencias_total"])
        bloqueado_ausencias = bool(snap["bloqueado_ausencias"])
    item = {
        "id_saida": s.id_saida,
        "codigo": s.codigo,
        "status": s.status or "",
        "exibicao": _status_exibicao(s.status),
        "servico": s.servico,
        "cliente": detail.dest_nome if detail else None,
        "bairro": detail.dest_bairro if detail else None,
        "endereco": endereco,
        "numero": (detail.dest_numero or "").strip() or None if detail else None,
        "cep": (detail.dest_cep or "").strip() or None if detail else None,
        "cidade": (detail.dest_cidade or "").strip() or None if detail else None,
        "estado": (detail.dest_estado or "").strip() or None if detail else None,
        "contato": detail.dest_contato if detail else None,
        "data": s.data,
        "data_hora_entrega": s.data_hora_entrega,
        "latitude": lat,
        "longitude": lon,
        "endereco_formatado": (detail.endereco_formatado or "").strip() or None if detail else None,
        "endereco_origem": (detail.endereco_origem or "").strip() or None if detail else None,
        "coord_precision": (detail.coord_precision or "").strip() or None if detail else None,
        "geocode_source": (getattr(detail, "geocode_source", None) or "").strip() or None if detail else None,
        "geocode_score": float(detail.geocode_score) if detail and detail.geocode_score is not None else None,
        "geocoded_at": detail.geocoded_at if detail and getattr(detail, "geocoded_at", None) else None,
        "possui_endereco": _possui_endereco(detail),
        "tentativa": (detail.tentativa if detail and getattr(detail, "tentativa", None) is not None else None) or 1,
        "tem_comprovante": tem_comprovante,
        "tem_qr_etiqueta": has_usable_qr_etiqueta(getattr(s, "qr_payload_raw", None)),
        "ausencias_total": ausencias_total,
        "bloqueado_ausencias": bloqueado_ausencias,
        "tipo_recebedor": (detail.tipo_recebedor or "").strip() or None if detail else None,
        "nome_recebedor": (detail.nome_recebedor or "").strip() or None if detail else None,
        "tipo_documento": (detail.tipo_documento or "").strip() or None if detail else None,
        "numero_documento": (detail.numero_documento or "").strip() or None if detail else None,
        "observacao_entrega": (detail.observacao_entrega or "").strip() or None if detail else None,
        "observacao_ocorrencia": (detail.observacao_ocorrencia or "").strip() or None if detail else None,
        "motivo_ocorrencia": (detail.motivo_ocorrencia or "").strip() or None if detail else None,
        "complemento": (detail.dest_complemento or "").strip() or None if detail else None,
        "data_hora_ocorrencia": data_hora_ocorrencia,
        "campos_obrigatorios": [],
        "campos_obrigatorios_entregue": [],
        "campos_obrigatorios_ausente": [],
    }
    _apply_campos_obrigatorios_to_item(item, s, db=db, campos_cache=campos_cache)
    return item


def _enriquecer_codigo_exibicao_entregas(
    db: Session,
    *,
    sub_base: str,
    items: List[Dict[str, Any]],
) -> None:
    """Preenche codigo_exibicao com identificação amigável nos avulsos (igual Registros)."""
    if not items or not sub_base:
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


def _parse_data_yyyy_mm_dd(raw: Optional[str]) -> Optional[date]:
    if not raw:
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        return None


def _periodo_quinzena_atual(ref: date) -> Tuple[date, date]:
    if ref.day <= 15:
        return date(ref.year, ref.month, 1), ref
    return date(ref.year, ref.month, 16), ref


def _status_normalizado_upper(status: Optional[str]) -> str:
    if not status:
        return ""
    return normalizar_status_saida(status).strip().upper()


def _valor_saida(precos: Dict[str, Decimal], saida: Saida) -> Decimal:
    t = _servico_tipo(saida.servico)
    if t == "Shopee":
        return precos["shopee"]
    if t == "Flex":
        return precos["flex"]
    return precos["avulso"]


def _precos_mobile_map(db: Session, sub_base: str, motoboy_id: int) -> Dict[str, Decimal]:
    precos = resolver_precos_motoboy(db, sub_base, motoboy_id=motoboy_id)
    return {
        "shopee": precos["shopee_valor"],
        "flex": precos["ml_valor"],
        "avulso": precos["avulso_valor"],
    }


def _valor_finalizado_hoje_motoboy(
    db: Session,
    *,
    sub_base: str,
    motoboy_id: int,
    hoje: date,
) -> Decimal:
    """Soma remuneração de pedidos com evento entregue/ausente na data de conclusão (calendário)."""
    ts_ini, ts_fim_excl = janela_timestamp_periodo(hoje, hoje)
    rows = db.scalars(
        select(Saida).where(
            Saida.sub_base == sub_base,
            Saida.motoboy_id == motoboy_id,
            Saida.codigo.isnot(None),
            Saida.status.in_([STATUS_ENTREGUE, STATUS_AUSENTE]),
            exists(
                select(1).where(
                    SaidaHistorico.id_saida == Saida.id_saida,
                    SaidaHistorico.evento.in_(("entregue", "ausente")),
                    SaidaHistorico.timestamp >= ts_ini,
                    SaidaHistorico.timestamp < ts_fim_excl,
                )
            ),
        )
    ).all()
    if not rows:
        return Decimal("0.00")
    precos = _precos_mobile_map(db, sub_base, motoboy_id)
    total = Decimal("0.00")
    for s in rows:
        total += _valor_saida(precos, s)
    return total.quantize(Decimal("0.01"))


def _resumo_rota_motoboy(
    db: Session,
    *,
    rota: RotasMotoboy,
    sub_base: str,
    motoboy_id: int,
) -> RotasResumoOut:
    ordem_raw = json.loads(rota.ordem_json) if isinstance(rota.ordem_json, str) else rota.ordem_json
    ids = [int(x) for x in (ordem_raw or [])]
    if not ids:
        return RotasResumoOut(
            rota_id=int(rota.id),
            paradas=0,
            pedidos=0,
            entregues=0,
            ausentes=0,
            pendentes=0,
            valor_total=Decimal("0.00"),
        )
    rows = db.scalars(
        select(Saida).where(
            Saida.id_saida.in_(ids),
            Saida.sub_base == sub_base,
            Saida.motoboy_id == motoboy_id,
        )
    ).all()
    rows_by_id = {int(s.id_saida): s for s in rows}
    details_map = _carregar_details_por_saida_ids(db, ids)
    from route_stops import build_route_stops

    stops = build_route_stops(ids, details_map)
    entregues = 0
    ausentes = 0
    pendentes = 0
    precos = _precos_mobile_map(db, sub_base, motoboy_id)
    valor_total = Decimal("0.00")
    for id_saida in ids:
        s = rows_by_id.get(id_saida)
        if not s:
            pendentes += 1
            continue
        status_up = _status_normalizado_upper(s.status)
        if status_up == STATUS_ENTREGUE:
            entregues += 1
            valor_total += _valor_saida(precos, s)
        elif status_up == STATUS_AUSENTE:
            ausentes += 1
            valor_total += _valor_saida(precos, s)
        elif status_up in (STATUS_SAIU_PARA_ENTREGA, STATUS_EM_ROTA):
            pendentes += 1
        else:
            pendentes += 1
    return RotasResumoOut(
        rota_id=int(rota.id),
        paradas=len(stops),
        pedidos=len(ids),
        entregues=entregues,
        ausentes=ausentes,
        pendentes=pendentes,
        valor_total=valor_total.quantize(Decimal("0.01")),
    )


def _marcacao_response(
    db: Session,
    saida: Saida,
    *,
    complemento: bool = False,
    motoboy_id: Optional[int] = None,
) -> dict:
    hoje = _hoje_operacional()
    data_op = _ctx_data_operacional_saida(db, saida)
    payload = {
        "ok": True,
        "id_saida": int(saida.id_saida),
        "entrega_atrasada": data_op < hoje,
        "data_operacional": data_op.isoformat(),
    }
    if complemento:
        payload["complemento"] = True
    if motoboy_id is not None:
        sync = sync_active_route_after_delivery_update(db, motoboy_id, int(saida.id_saida))
        payload["rota_sync"] = sync
    return payload


def _filtrar_por_data_operacional(
    db: Session,
    saidas: List[Saida],
    data_ref: Optional[date],
) -> List[Saida]:
    """Filtra pelo dia operacional com contexto completo (escrito / iniciar-rota)."""
    if not saidas or data_ref is None:
        return list(saidas)
    ctx_map = carregar_contexto_operacional(db, [s.id_saida for s in saidas])
    out: List[Saida] = []
    for s in saidas:
        ctx = ctx_map.get(s.id_saida)
        if deve_excluir_saida_operacional(ctx):
            continue
        ts = timestamp_operacional_saida(ctx, s.timestamp)
        if ts and ts.date() == data_ref:
            out.append(s)
    return out


def _filtrar_por_data_operacional_leve(
    db: Session,
    saidas: List[Saida],
    data_ref: Optional[date],
) -> List[Saida]:
    """Mesma regra de dia operacional, via marcos leves (GET listagem)."""
    if not saidas or data_ref is None:
        return list(saidas)
    marcos_map = carregar_marcos_operacionais_fechamento(db, [s.id_saida for s in saidas])
    out: List[Saida] = []
    for s in saidas:
        ts = timestamp_operacional_marcos(marcos_map.get(s.id_saida), s.timestamp)
        if ts and ts.date() == data_ref:
            out.append(s)
    return out


def _ctx_data_operacional_saida(db: Session, saida: Saida) -> date:
    hoje = _hoje_operacional()
    # Fast path: saída do dia corrente não precisa carregar histórico inteiro.
    if saida.data == hoje:
        return hoje
    ts = saida.timestamp
    if ts is not None:
        try:
            if ts.date() == hoje:
                return hoje
        except Exception:
            pass
    ctx_map = carregar_contexto_operacional(db, [saida.id_saida])
    ctx = ctx_map.get(saida.id_saida)
    ts_op = (ctx.operacional_ts if ctx and ctx.operacional_ts else None) or saida.timestamp
    return ts_op.date() if ts_op else (saida.data or hoje)


def _scan_needs_qr_update(saida: Saida, qr_payload_raw: Optional[str], servico: Optional[str]) -> bool:
    return needs_qr_update(saida, qr_payload_raw, servico)


def _scan_response_com_qr(base: dict, qr_result: Optional[dict] = None) -> dict:
    out = dict(base)
    if qr_result:
        out.update(qr_flags_for_response(qr_result))
    return out


def _sessao_da_releitura(db: Session, saida: Saida, *, sub_base: str, motoboy_id: Optional[int], fluxo: bool, user_id: Optional[int]):
    """Devolve a sessão real do bip repetido sem recalcular totais."""
    if not fluxo or motoboy_id is None:
        return None, False
    from saida_sessao_service import localizar_sessao_do_item

    sessao = localizar_sessao_do_item(
        db,
        id_saida=int(saida.id_saida),
        sub_base=sub_base,
        motoboy_id=int(motoboy_id),
    )
    if sessao is None and normalizar_status_saida(saida.status) == STATUS_AGUARDANDO_CONFIRMACAO:
        return incluir_saida_na_sessao(
            db,
            saida=saida,
            sub_base=sub_base,
            motoboy_id=int(motoboy_id),
            user_id=user_id,
            flag_ja_validada=True,
        ), True
    return sessao, False


def _scan_session_payload(sessao=None, *, ativo: bool, db: Optional[Session] = None) -> dict:
    campos = campos_sessao_leitura(db, sessao) if db is not None else {
        "sessao_id": int(sessao.id) if sessao is not None else None,
        "sessao_status": sessao.estado if sessao is not None else None,
        "sessao_total": None,
        "sessao_versao": int(sessao.versao or 0) if sessao is not None else None,
    }
    return {
        "fluxo_confirmacao_ativo": bool(ativo),
        "sessao_id": campos["sessao_id"],
        "sessao_status": campos["sessao_status"],
        "sessao_total": campos["sessao_total"],
        "sessao_versao": campos["sessao_versao"],
    }


def _scan_item_leve(
    saida: Saida,
    detail: Optional[SaidaDetail] = None,
    *,
    db: Optional[Session] = None,
    campos_cache: Optional[Dict[tuple, List[str]]] = None,
) -> dict:
    """Resposta de scan: inclui campos obrigatórios via cache da sub_base (sem N+1)."""
    cache = campos_cache
    if cache is None and db is not None:
        sb = (getattr(saida, "sub_base", None) or "").strip()
        cache = build_campos_cache_for_sub_base(db, sub_base=sb) if sb else {}
    return _saida_to_item(saida, detail, db=None, campos_cache=cache if cache is not None else {})


def _payload_nova_saida_mesmo_entregador(
    *,
    data_operacional_anterior: date,
    data_operacional_nova: date,
    id_motoboy: Optional[int],
    confirmado_por: Optional[str],
    origem: str,
) -> str:
    return json.dumps(
        {
            "tipo_evento": "nova_saida_mesmo_entregador",
            "data_operacional_anterior": data_operacional_anterior.isoformat(),
            "data_operacional_nova": data_operacional_nova.isoformat(),
            "id_motoboy": int(id_motoboy) if id_motoboy is not None else None,
            "confirmado_por": confirmado_por or "",
            "origem": origem or "mobile",
            "data_hora_confirmacao": datetime.now().isoformat(sep=" ", timespec="seconds"),
        },
        ensure_ascii=False,
    )


# ============================================================
# GET /mobile/entregas
# ============================================================
@router.get("/entregas", response_model=List[EntregaListItem])
def listar_entregas(
    status: Optional[str] = None,
    dia: Optional[str] = None,
    data: Optional[str] = None,
    subtipo: Optional[str] = Query(
        None,
        description="Para status=finalizadas: entregue (padrão) ou cancelado",
    ),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """Lista entregas do motoboy. status=pendente | finalizadas | ausentes.
    dia=hoje + data (YYYY-MM-DD): filtra finalizadas por data_hora_entrega e ausentes por data.
    Sem data em pendente: retorna todos os pendentes (comportamento do filtro "todos").
    """
    motoboy_id = user.motoboy_id
    sub_base = user.sub_base
    if not sub_base:
        raise HTTPException(status_code=403, detail="Sub-base não definida.")
    # Filtro por data: quando dia=hoje (ou data enviada) para pendentes/finalizadas/ausentes
    usar_filtro_hoje = (dia == "hoje") or (status in ("pendente", "finalizadas", "ausentes") and data)
    if usar_filtro_hoje:
        if data:
            try:
                hoje = date.fromisoformat(data.strip())
            except ValueError:
                hoje = _hoje_operacional()
        else:
            hoje = _hoje_operacional()
    else:
        hoje = None

    q = select(Saida).where(
        Saida.sub_base == sub_base,
        Saida.motoboy_id == motoboy_id,
        Saida.codigo.isnot(None),
    )
    ts_ini = ts_fim_excl = None
    if hoje is not None:
        ts_ini, ts_fim_excl = janela_timestamp_periodo(hoje, hoje)
    if status == "pendente":
        q = q.where(Saida.status.in_(_STATUS_PENDENTE_MOBILE))
    elif status == "finalizadas":
        subtipo_norm = (subtipo or "entregue").strip().lower()
        if subtipo_norm == "cancelado":
            q = q.where(Saida.status == STATUS_CANCELADO)
        else:
            q = q.where(Saida.status == STATUS_ENTREGUE)
        if hoje is not None and ts_ini is not None and ts_fim_excl is not None:
            if subtipo_norm == "cancelado":
                subq_cancel = select(1).where(
                    SaidaHistorico.id_saida == Saida.id_saida,
                    SaidaHistorico.evento == "cancelado",
                    SaidaHistorico.timestamp >= ts_ini,
                    SaidaHistorico.timestamp < ts_fim_excl,
                )
                q = q.where(exists(subq_cancel))
            else:
                subq_entregue = select(1).where(
                    SaidaHistorico.id_saida == Saida.id_saida,
                    SaidaHistorico.evento == "entregue",
                    SaidaHistorico.timestamp >= ts_ini,
                    SaidaHistorico.timestamp < ts_fim_excl,
                )
                q = q.where(exists(subq_entregue))
    elif status == "ausentes":
        q = q.where(Saida.status == STATUS_AUSENTE)
        if hoje is not None and ts_ini is not None and ts_fim_excl is not None:
            # Filtro "ausentes hoje": evento ausente no histórico na janela do dia.
            subq_ausente = select(1).where(
                SaidaHistorico.id_saida == Saida.id_saida,
                SaidaHistorico.evento == "ausente",
                SaidaHistorico.timestamp >= ts_ini,
                SaidaHistorico.timestamp < ts_fim_excl,
            )
            q = q.where(exists(subq_ausente))
    q = q.order_by(Saida.data.desc(), Saida.timestamp.desc())

    rows = run_db_query_with_retry(db, lambda: db.scalars(q).all())
    if status == "pendente" and hoje is not None:
        rows = _filtrar_por_data_operacional_leve(db, rows, hoje)
    ids = [int(s.id_saida) for s in rows]
    details_map = _carregar_details_por_saida_ids(db, ids)
    ocorrencia_map = _carregar_data_hora_ocorrencia_map(db, ids)
    campos_cache = build_campos_cache_for_sub_base(db, sub_base=sub_base)
    out = []
    for s in rows:
        sid = int(s.id_saida)
        item = _saida_to_item(
            s,
            details_map.get(sid),
            data_hora_ocorrencia=ocorrencia_map.get(sid),
            db=db,
            campos_cache=campos_cache,
        )
        out.append(item)
    _enriquecer_codigo_exibicao_entregas(db, sub_base=sub_base, items=out)
    return out


@router.get("/entregas/extrato", response_model=ExtratoFinanceiroOut)
def extrato_financeiro_motoboy(
    data_inicio: Optional[str] = Query(None, description="YYYY-MM-DD"),
    data_fim: Optional[str] = Query(None, description="YYYY-MM-DD"),
    status_filtro: str = Query("grupo_entregue", description="grupo_entregue | todos | cancelados"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    motoboy_id = user.motoboy_id
    sub_base = user.sub_base
    if not sub_base:
        raise HTTPException(status_code=403, detail="Sub-base não definida.")

    hoje = _hoje_operacional()
    inicio_in = _parse_data_yyyy_mm_dd(data_inicio)
    fim_in = _parse_data_yyyy_mm_dd(data_fim)
    if inicio_in is None or fim_in is None:
        periodo_inicio, periodo_fim = _periodo_quinzena_atual(hoje)
    else:
        periodo_inicio, periodo_fim = inicio_in, fim_in
    if periodo_inicio > periodo_fim:
        raise HTTPException(status_code=400, detail="data_inicio deve ser menor ou igual a data_fim.")

    modo = (status_filtro or "grupo_entregue").strip().lower()
    if modo not in ("grupo_entregue", "todos", "cancelados"):
        modo = "grupo_entregue"

    # Mesmo recorte inicial do fechamento: só o timestamp da saída no período.
    # A data da leitura ou reatribuição continua filtrando o dia depois desta busca.
    dt_inicio = datetime.combine(periodo_inicio, datetime.min.time())
    dt_fim_exclusivo = datetime.combine(periodo_fim + timedelta(days=1), datetime.min.time())
    q = select(Saida).where(
        Saida.sub_base == sub_base,
        Saida.motoboy_id == motoboy_id,
        Saida.codigo.isnot(None),
        Saida.timestamp >= dt_inicio,
        Saida.timestamp < dt_fim_exclusivo,
    ).order_by(Saida.data.desc(), Saida.timestamp.desc())
    rows_all = run_db_query_with_retry(db, lambda: db.scalars(q).all())
    rows_periodo = list(rows_all)
    op_ctx_map = carregar_contexto_operacional(db, [s.id_saida for s in rows_periodo])
    rows: List[Saida] = []
    for s in rows_periodo:
        ctx = op_ctx_map.get(s.id_saida)
        if deve_excluir_saida_operacional(ctx):
            continue
        ts_op = timestamp_operacional_saida(ctx, s.timestamp)
        if ts_op is None:
            continue
        if ts_op.date() < periodo_inicio or ts_op.date() > periodo_fim:
            continue
        rows.append(s)

    # Ocorrência fica fora do filtro padrão, como no fechamento. Cancelado tem filtro próprio.
    grupo_entregue = {STATUS_SAIU_PARA_ENTREGA, STATUS_EM_ROTA, STATUS_ENTREGUE}
    precos = resolver_precos_motoboy(db, sub_base, motoboy_id=motoboy_id)
    precos_mobile = {
        "shopee": precos["shopee_valor"],
        "flex": precos["ml_valor"],
        "avulso": precos["avulso_valor"],
    }
    valor_feitos = Decimal("0.00")
    valor_cancelados = Decimal("0.00")
    total_associados = 0
    total_filtrados = 0
    total_cancelados = 0
    por_servico = {"Shopee": 0, "Flex": 0, "Avulso": 0}
    itens_cancelados_periodo: List[ExtratoPedidoItem] = []
    dias_map: Dict[str, Dict[str, Decimal | int | List[ExtratoPedidoItem]]] = {}

    for s in rows:
        status_up = _status_normalizado_upper(s.status)
        is_cancelado = status_up == STATUS_CANCELADO
        is_encerrado = status_up == STATUS_ENCERRADO_SISTEMA
        is_grupo_entregue = status_up in grupo_entregue
        if modo == "cancelados":
            passa_filtro = is_cancelado
        elif modo == "todos":
            passa_filtro = True
        else:
            passa_filtro = is_grupo_entregue

        ctx = op_ctx_map.get(s.id_saida)
        ts_op = (ctx.operacional_ts if ctx and ctx.operacional_ts else None) or s.timestamp
        d = ts_op.date().isoformat() if ts_op else ""
        if d and d not in dias_map:
            dias_map[d] = {
                "total_pacotes_associados": 0,
                "total_pacotes_filtrados": 0,
                "valor_feitos": Decimal("0.00"),
                "valor_cancelados": Decimal("0.00"),
                "itens": [],
                "itens_cancelados": [],
            }

        item_preco = Decimal("0.00") if is_encerrado else _valor_saida(precos_mobile, s)
        item_preco = item_preco.quantize(Decimal("0.01"))
        pedido = ExtratoPedidoItem(
            id_saida=s.id_saida,
            codigo=s.codigo,
            status=s.status or "",
            exibicao=_status_exibicao(s.status),
            servico=_servico_tipo(s.servico),
            valor=item_preco,
        )

        if is_cancelado:
            total_cancelados += 1
            valor_cancelados += item_preco
            itens_cancelados_periodo.append(pedido)
            if d:
                dias_map[d]["valor_cancelados"] += item_preco
                dias_map[d]["itens_cancelados"].append(pedido)
        else:
            total_associados += 1
            if d:
                dias_map[d]["total_pacotes_associados"] += 1
            if is_grupo_entregue:
                valor_feitos += item_preco
                if d:
                    dias_map[d]["valor_feitos"] += item_preco

        if not passa_filtro:
            continue
        total_filtrados += 1
        if d:
            dias_map[d]["total_pacotes_filtrados"] += 1
            dias_map[d]["itens"].append(pedido)

        tipo = _servico_tipo(s.servico)
        if tipo in por_servico:
            por_servico[tipo] += 1

    valor_total = valor_extrato_por_filtro(valor_feitos, valor_cancelados, modo)
    dias = []
    for d, v in dias_map.items():
        so_cancelados_visiveis = modo == "grupo_entregue" and bool(v["itens_cancelados"])
        if int(v["total_pacotes_filtrados"]) <= 0 and not so_cancelados_visiveis:
            continue
        dias.append(
            ExtratoDiaItem(
                data=d,
                total_pacotes_associados=int(v["total_pacotes_associados"]),
                total_pacotes_filtrados=int(v["total_pacotes_filtrados"]),
                valor_dia=valor_extrato_por_filtro(
                    Decimal(v["valor_feitos"]),
                    Decimal(v["valor_cancelados"]),
                    modo,
                ),
                valor_feitos=Decimal(v["valor_feitos"]).quantize(Decimal("0.01")),
                valor_cancelados=Decimal(v["valor_cancelados"]).quantize(Decimal("0.01")),
                itens=list(v["itens"]),
                itens_cancelados=list(v["itens_cancelados"]) if modo == "grupo_entregue" else [],
            )
        )
    dias.sort(key=lambda item: item.data, reverse=True)

    # Rótulo amigável do avulso (busca em Minhas entregas).
    extrato_itens: List[ExtratoPedidoItem] = []
    for dia in dias:
        extrato_itens.extend(dia.itens)
        extrato_itens.extend(dia.itens_cancelados or [])
    extrato_itens.extend(itens_cancelados_periodo)
    if extrato_itens and sub_base:
        as_dicts: List[Dict[str, Any]] = [
            {
                "id_saida": int(p.id_saida),
                "codigo": p.codigo,
                "servico": p.servico,
            }
            for p in extrato_itens
        ]
        _enriquecer_codigo_exibicao_entregas(db, sub_base=sub_base, items=as_dicts)
        labels = {
            int(d["id_saida"]): d.get("codigo_exibicao")
            for d in as_dicts
            if d.get("codigo_exibicao")
        }
        for p in extrato_itens:
            label = labels.get(int(p.id_saida))
            if label:
                p.codigo_exibicao = label

    fechamentos_periodo = run_db_query_with_retry(
        db,
        lambda: db.execute(
            select(
                EntregadorFechamento.periodo_inicio,
                EntregadorFechamento.periodo_fim,
                EntregadorFechamento.status,
            ).where(
                EntregadorFechamento.sub_base == sub_base,
                EntregadorFechamento.id_motoboy == motoboy_id,
                EntregadorFechamento.periodo_inicio <= periodo_fim,
                EntregadorFechamento.periodo_fim >= periodo_inicio,
            )
        ).all(),
    )
    situacao = situacao_fechamento_periodo(
        [(r[0], r[1], r[2]) for r in fechamentos_periodo],
        periodo_inicio,
        periodo_fim,
    )

    return ExtratoFinanceiroOut(
        periodo_inicio=periodo_inicio.isoformat(),
        periodo_fim=periodo_fim.isoformat(),
        status_filtro=modo,
        valor_a_receber=valor_total,
        valor_feitos=valor_feitos.quantize(Decimal("0.01")),
        valor_cancelados=valor_cancelados.quantize(Decimal("0.01")),
        total_pacotes_associados=total_associados,
        total_pacotes_filtrados=total_filtrados,
        total_cancelados=total_cancelados,
        resumo_por_servico={
            "shopee": por_servico["Shopee"],
            "flex": por_servico["Flex"],
            "avulso": por_servico["Avulso"],
        },
        dias=dias,
        itens_cancelados=itens_cancelados_periodo if modo == "grupo_entregue" else [],
        situacao_fechamento=situacao,
    )


# ============================================================
# GET /mobile/entregas/resumo
# ============================================================
@router.get("/entregas/resumo")
def resumo_entregas(
    data: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """Contadores: pendentes, finalizadas_hoje, ausentes, atraso_d1.
    data (opcional, YYYY-MM-DD): data local do app para 'hoje'; finalizadas_hoje e atraso_d1 usam essa data.
    Sem data, usa date.today() do servidor.
    """
    motoboy_id = user.motoboy_id
    sub_base = user.sub_base
    if not sub_base:
        raise HTTPException(status_code=403, detail="Sub-base não definida.")

    if data:
        try:
            hoje = date.fromisoformat(data.strip())
        except ValueError:
            hoje = _hoje_operacional()
    else:
        hoje = _hoje_operacional()

    # Pendentes/atraso: marcos leves (último atrib/inv + último marco), sem histórico completo.
    rows_pendentes_all = db.execute(
        select(Saida.id_saida, Saida.timestamp).where(
            Saida.sub_base == sub_base,
            Saida.motoboy_id == motoboy_id,
            Saida.codigo.isnot(None),
            Saida.status.in_(_STATUS_PENDENTE_MOBILE),
        )
    ).all()
    marcos_map = carregar_marcos_operacionais_fechamento(
        db, [int(r.id_saida) for r in rows_pendentes_all]
    )
    pendentes, atraso_d1 = contar_pendentes_atraso_operacional(
        [
            timestamp_operacional_marcos(marcos_map.get(int(r.id_saida)), r.timestamp)
            for r in rows_pendentes_all
        ],
        hoje,
    )

    ts_ini, ts_fim_excl = janela_timestamp_periodo(hoje, hoje)
    subq_entregue_hoje = exists(
        select(1).where(
            SaidaHistorico.id_saida == Saida.id_saida,
            SaidaHistorico.evento == "entregue",
            SaidaHistorico.timestamp >= ts_ini,
            SaidaHistorico.timestamp < ts_fim_excl,
        )
    )
    subq_ausente_hoje = exists(
        select(1).where(
            SaidaHistorico.id_saida == Saida.id_saida,
            SaidaHistorico.evento == "ausente",
            SaidaHistorico.timestamp >= ts_ini,
            SaidaHistorico.timestamp < ts_fim_excl,
        )
    )
    # Uma round-trip para os quatro contadores de status (antes: 4 COUNTs).
    contagens = db.execute(
        select(
            func.count()
            .filter(and_(Saida.status == STATUS_ENTREGUE, subq_entregue_hoje))
            .label("finalizadas_hoje"),
            func.count()
            .filter(and_(Saida.status == STATUS_AUSENTE, subq_ausente_hoje))
            .label("ausentes_hoje"),
            func.count().filter(Saida.status == STATUS_AUSENTE).label("ausentes"),
            func.count()
            .filter(Saida.status.in_(_STATUS_PODE_INICIAR_ROTA))
            .label("tem_saiu"),
        ).where(
            Saida.sub_base == sub_base,
            Saida.motoboy_id == motoboy_id,
            Saida.codigo.isnot(None),
        )
    ).one()
    finalizadas_hoje = int(contagens.finalizadas_hoje or 0)
    ausentes_hoje = int(contagens.ausentes_hoje or 0)
    ausentes = int(contagens.ausentes or 0)
    tem_saiu_para_entrega = int(contagens.tem_saiu or 0)
    total_finalizado_hoje = finalizadas_hoje + ausentes_hoje

    valor_finalizado_hoje = _valor_finalizado_hoje_motoboy(
        db, sub_base=sub_base, motoboy_id=motoboy_id, hoje=hoje
    )

    return {
        "pendentes": pendentes,
        "finalizadas_hoje": finalizadas_hoje,
        "ausentes_hoje": ausentes_hoje,
        "total_finalizado_hoje": total_finalizado_hoje,
        "pode_iniciar_rota": tem_saiu_para_entrega > 0,
        "ausentes": ausentes,
        "atraso_d1": atraso_d1,
        "valor_finalizado_hoje": valor_finalizado_hoje,
    }


# ============================================================
# POST /mobile/iniciar-rota
# ============================================================


@router.get("/saida-sessoes/pendentes")
@router.get("/sessoes-saida/pendentes-confirmacao")
def listar_saida_sessoes_pendentes(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    sub_base = (user.sub_base or "").strip()
    motoboy_id = int(user.motoboy_id)
    ativo = fluxo_confirmacao_ativo(db, sub_base)
    sessoes = (
        sessoes_pendentes_motoboy(db, sub_base=sub_base, motoboy_id=motoboy_id)
        if ativo
        else []
    )
    if ativo:
        aberta = obter_sessao_aberta(db, sub_base=sub_base, motoboy_id=motoboy_id)
        if aberta is not None:
            sessoes = [aberta, *sessoes]
    ids = [int(s.id) for s in sessoes]
    por_sessao = {int(s.id): s for s in sessoes}
    rows = []
    if ids:
        rows = db.execute(
            select(SaidaSessaoItem, Saida)
            .join(Saida, Saida.id_saida == SaidaSessaoItem.id_saida)
            .where(
                SaidaSessaoItem.sessao_id.in_(ids),
                SaidaSessaoItem.ativo_operacional.is_(True),
                Saida.sub_base == sub_base,
                Saida.motoboy_id == motoboy_id,
                Saida.status == STATUS_AGUARDANDO_CONFIRMACAO,
            )
            .order_by(SaidaSessaoItem.incluido_em, SaidaSessaoItem.id)
        ).all()
    itens = []
    for item, saida in rows:
        sessao = por_sessao.get(int(item.sessao_id))
        lote_finalizado = sessao is not None and sessao.estado == "FINALIZADA"
        finalizada_em = sessao.finalizada_em.isoformat() if sessao and sessao.finalizada_em else None
        itens.append(
            {
                "sessao_id": int(item.sessao_id),
                "id_saida": int(saida.id_saida),
                "codigo": saida.codigo,
                "servico": saida.servico,
                "situacao": STATUS_AGUARDANDO_CONFIRMACAO,
                "situacao_label": "Aguardando confirmação de saída",
                "acao": "SESSAO_LEITURA_FINALIZADA" if lote_finalizado else "LEITURA_SAIDA",
                "acao_label": (
                    "Lote de leitura finalizado" if lote_finalizado else "Pacote lido"
                ),
                "finalizada_em": finalizada_em,
            }
        )
    return {
        "fluxo_confirmacao_ativo": ativo,
        "sessao_ids": ids,
        "total": len(itens),
        "quantidade": len(itens),
        "itens": itens,
    }


@router.post("/saida-sessoes/confirmar")
@router.post("/sessoes-saida/confirmar")
def confirmar_saida_sessoes(
    body: ConfirmarSaidaSessoesBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    sub_base = (user.sub_base or "").strip()
    if not fluxo_confirmacao_ativo(db, sub_base):
        raise HTTPException(409, detail={"code": "FLUXO_SESSOES_DESABILITADO"})
    replay = buscar_confirmacao_idempotente(
        db,
        sub_base=sub_base,
        motoboy_id=int(user.motoboy_id),
        chave_idempotente=body.chave_idempotente,
    )
    if replay is not None:
        return replay
    try:
        sessao_ids = {int(sessao_id) for sessao_id in body.sessao_ids}
        aberta = obter_sessao_aberta(
            db,
            sub_base=sub_base,
            motoboy_id=int(user.motoboy_id),
            bloquear=True,
        )
        if aberta is not None:
            finalizada = finalizar_sessao(
                db,
                sub_base=sub_base,
                motoboy_id=int(user.motoboy_id),
                user_id=getattr(user, "id", None),
                sessao_id=int(aberta.id),
            )
            if finalizada.estado == "FINALIZADA":
                sessao_ids.add(int(finalizada.id))
        sessao_ids.update(
            int(s.id)
            for s in sessoes_pendentes_motoboy(
                db, sub_base=sub_base, motoboy_id=int(user.motoboy_id)
            )
        )
        if not sessao_ids:
            return {
                "sessao_ids": [],
                "ids_confirmados": [],
                "ids_removidos": [],
                "total_confirmado": 0,
                "idempotente": True,
            }
        resultado = confirmar_sessoes_motoboy(
            db,
            sub_base=sub_base,
            motoboy_id=int(user.motoboy_id),
            sessao_ids=sorted(sessao_ids),
            ids_removidos=body.ids_removidos,
            user_id=getattr(user, "id", None),
            chave_idempotente=body.chave_idempotente,
        )
        db.commit()
        return resultado
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        logger.exception("confirmar_saida_sessoes_failed")
        raise HTTPException(500, detail="Não foi possível confirmar a saída.") from exc


def _upsert_conferencia_motoboy_iniciar(
    db: Session,
    *,
    user: User,
    sub_base: str,
    motoboy_id: int,
    qtd: int,
) -> None:
    """Cria/atualiza conferência de saída após o motoboy iniciar entrega/rota."""
    if qtd <= 0:
        return
    from conferencia_saida_service import (
        owner_conferencia_habilitada,
        upsert_conferencia_apos_iniciar_rota,
    )

    if not owner_conferencia_habilitada(db, sub_base, user):
        return
    _row, virou_reconferir = upsert_conferencia_apos_iniciar_rota(
        db,
        sub_base=sub_base,
        motoboy_id=int(motoboy_id),
        data_ref=_hoje_operacional(),
        qtd=qtd,
    )
    if not virou_reconferir:
        return
    try:
        from conferencia_saida_service import carregar_nomes_motoboy
        from push_notification_service import send_to_staff_sub_base

        nomes = carregar_nomes_motoboy(db, [int(motoboy_id)])
        nome = nomes.get(int(motoboy_id)) or f"Motoboy {motoboy_id}"
        data_ref = _hoje_operacional()
        send_to_staff_sub_base(
            db,
            sub_base=sub_base,
            tipo="reconferir_saida",
            title="Reconferência necessária",
            body=f"Reconferir do {nome}",
            data={
                "motoboy_id": int(motoboy_id),
                "data_ref": data_ref.isoformat(),
                "sub_base": sub_base,
            },
        )
    except Exception:
        logger.exception("push_reconferir_failed motoboy_id=%s", motoboy_id)


@router.post("/iniciar-rota")
def iniciar_rota(
    body: Optional[IniciarRotaBody] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """Atualiza SAIU_PARA_ENTREGA/saiu para EM_ROTA. Se body.delivery_ids for enviado, só esses id_saida; senão, todas do motoboy."""
    motoboy_id = user.motoboy_id
    sub_base = user.sub_base
    if not sub_base:
        raise HTTPException(status_code=403, detail="Sub-base não definida.")
    if fluxo_confirmacao_ativo(db, sub_base):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "USE_CONFIRMAR_SAIDA",
                "message": "Confirme a saída; a rota só inicia em 'Iniciar rota'.",
            },
        )

    if body and body.delivery_ids:
        ids = body.delivery_ids
        # Inclui legado "saiu" e já EM_ROTA (reentrada / Preparar rota) para não zerar a conferência.
        result = db.execute(
            select(Saida).where(
                Saida.id_saida.in_(ids),
                Saida.sub_base == sub_base,
                Saida.motoboy_id == motoboy_id,
                Saida.status.in_(_STATUS_INICIAR_ROTA),
            )
        )
        all_rows = list(result.scalars().all())
    else:
        # Sem IDs: só o dia operacional atual (evita atualizar milhares de históricos).
        # Prefiltro SQL reduz candidatos antes do contexto operacional.
        hoje = _hoje_operacional()
        cutoff = hoje - timedelta(days=1)
        result = db.execute(
            select(Saida).where(
                Saida.sub_base == sub_base,
                Saida.motoboy_id == motoboy_id,
                Saida.status.in_(_STATUS_INICIAR_ROTA),
                or_(
                    Saida.data >= cutoff,
                    func.date(Saida.timestamp) >= cutoff,
                ),
            )
        )
        all_rows = _filtrar_por_data_operacional(db, list(result.scalars().all()), hoje)

    rows_to_update = [
        s
        for s in all_rows
        if normalizar_status_saida(s.status) in ("saiu", STATUS_SAIU_PARA_ENTREGA)
    ]
    for s in rows_to_update:
        status_antes = normalizar_status_saida(s.status) or (s.status or STATUS_SAIU_PARA_ENTREGA)
        s.status = STATUS_EM_ROTA
        db.add(
            SaidaHistorico(
                id_saida=s.id_saida,
                evento="em_rota",
                status_anterior=status_antes,
                status_novo=STATUS_EM_ROTA,
                user_id=user.id,
            )
        )
    atualizados = len(rows_to_update)
    # Conferência usa o total da sessão (inclui pacotes já EM_ROTA).
    qtd_conferencia = len(all_rows)
    _upsert_conferencia_motoboy_iniciar(
        db,
        user=user,
        sub_base=sub_base,
        motoboy_id=int(motoboy_id),
        qtd=qtd_conferencia,
    )
    db.commit()
    return {"atualizados": atualizados}


def _parse_route_updated_at_header(value: Optional[str]) -> Optional[datetime]:
    if not value or not str(value).strip():
        return None
    raw = str(value).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def _rota_updated_at(rota: RotasMotoboy) -> datetime:
    if getattr(rota, "updated_at", None):
        return rota.updated_at
    if getattr(rota, "iniciado_em", None):
        return rota.iniciado_em
    return datetime.utcnow()


def _find_open_rota(
    db: Session,
    *,
    motoboy_id: int,
    sub_base: str,
    ref_date: date,
) -> Optional[RotasMotoboy]:
    for status in ("ativa", "preparando"):
        rota = db.scalar(
            select(RotasMotoboy)
            .where(
                RotasMotoboy.motoboy_id == motoboy_id,
                RotasMotoboy.data == ref_date,
                RotasMotoboy.status == status,
                RotasMotoboy.finalizado_em.is_(None),
            )
            .where(
                (RotasMotoboy.sub_base == sub_base) | (RotasMotoboy.sub_base.is_(None))
            )
            .order_by(RotasMotoboy.updated_at.desc().nullslast(), RotasMotoboy.iniciado_em.desc().nullslast())
            .limit(1)
        )
        if rota:
            if rota.sub_base is None:
                rota.sub_base = sub_base
            return rota
    return None


def _upsert_rota_preparando(
    db: Session,
    *,
    motoboy_id: int,
    sub_base: str,
    ref_date: date,
    ordem: List[int],
    optimization_mode: Optional[str] = None,
    optimization_input_hash: Optional[str] = None,
    distancia_total_m: Optional[int] = None,
    duracao_total_s: Optional[int] = None,
    polyline_encoded: Optional[str] = None,
    geometry_provider: Optional[str] = None,
) -> RotasMotoboy:
    exigir_confirmacao_saidas(db, sub_base=sub_base, saida_ids=ordem)
    from datetime import timezone as _tz

    from routing.hashes import order_hash

    existing = _find_open_rota(db, motoboy_id=motoboy_id, sub_base=sub_base, ref_date=ref_date)
    now = datetime.utcnow()

    geom_status = "missing"
    geom_hash = None
    if polyline_encoded and geometry_provider:
        geom_status = "valid"
        geom_hash = order_hash(ordem)

    if existing and existing.status == "ativa":
        # PRD-013: persiste só o sufixo; prefixo até parada_atual permanece congelado.
        ordem_atual = json.loads(existing.ordem_json) if isinstance(existing.ordem_json, str) else existing.ordem_json
        if not isinstance(ordem_atual, list):
            ordem_atual = []
        parada = int(existing.parada_atual or 0)
        prefix = [int(x) for x in ordem_atual[:parada]]
        # `ordem` pode ser a ordem completa ou só o sufixo; normaliza pelo prefixo.
        ordem_ints = [int(x) for x in ordem]
        if prefix and ordem_ints[: len(prefix)] == prefix:
            nova_ordem = ordem_ints
        else:
            nova_ordem = prefix + [sid for sid in ordem_ints if sid not in prefix]
        if set(nova_ordem) != set(int(x) for x in ordem_atual):
            # Otimização parcial não pode adicionar/remover ids; só reordenar futuros.
            return existing
        if nova_ordem[:parada] != prefix:
            return existing
        rev = int(getattr(existing, "route_revision", 0) or 0) + 1
        existing.ordem_json = json.dumps(nova_ordem)
        existing.updated_at = now
        existing.route_revision = rev
        existing.optimization_mode = optimization_mode
        existing.optimization_input_hash = optimization_input_hash
        existing.optimized_at = datetime.now(_tz.utc)
        existing.distancia_total_m = distancia_total_m
        existing.duracao_total_s = duracao_total_s
        if polyline_encoded and geometry_provider:
            existing.polyline_encoded = polyline_encoded
            existing.geometry_provider = geometry_provider
            existing.geometry_status = geom_status
            existing.geometry_order_hash = geom_hash
        else:
            existing.geometry_status = "stale" if existing.polyline_encoded else "missing"
            if not polyline_encoded:
                existing.geometry_order_hash = None
        db.commit()
        db.refresh(existing)
        return existing

    if existing and existing.status == "preparando":
        rev = int(getattr(existing, "route_revision", 0) or 0) + 1
        existing.ordem_json = json.dumps(ordem)
        existing.parada_atual = 0
        existing.updated_at = now
        existing.sub_base = sub_base
        existing.route_revision = rev
        existing.optimization_mode = optimization_mode
        existing.optimization_input_hash = optimization_input_hash
        existing.optimized_at = datetime.now(_tz.utc)
        existing.distancia_total_m = distancia_total_m
        existing.duracao_total_s = duracao_total_s
        if polyline_encoded and geometry_provider:
            existing.polyline_encoded = polyline_encoded
            existing.geometry_provider = geometry_provider
            existing.geometry_status = geom_status
            existing.geometry_order_hash = geom_hash
        else:
            existing.geometry_status = "stale" if existing.polyline_encoded else "missing"
            if not polyline_encoded:
                existing.geometry_order_hash = None
        db.commit()
        db.refresh(existing)
        return existing

    rota = RotasMotoboy(
        motoboy_id=motoboy_id,
        sub_base=sub_base,
        data=ref_date,
        status="preparando",
        ordem_json=json.dumps(ordem),
        parada_atual=0,
        updated_at=now,
        route_revision=1,
        optimization_mode=optimization_mode,
        optimization_input_hash=optimization_input_hash,
        optimized_at=datetime.now(_tz.utc),
        distancia_total_m=distancia_total_m,
        duracao_total_s=duracao_total_s,
        polyline_encoded=polyline_encoded,
        geometry_provider=geometry_provider,
        geometry_status=geom_status if polyline_encoded else "missing",
        geometry_order_hash=geom_hash,
    )
    db.add(rota)
    db.commit()
    db.refresh(rota)
    return rota


# ============================================================
# POST /mobile/rotas/otimizar
# ============================================================
@router.post("/rotas/otimizar", response_model=RotasOtimizarOut)
def rotas_otimizar(
    body: RotasOtimizarBody,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """Otimiza ordem das entregas (OSRM ou Google conforme feature flags)."""
    from routing.config import get_geometry_provider, get_google_cost_objective, get_optimization_provider
    from routing.geometry_cas import geometry_payload_for_api
    from routing.hashes import optimization_input_hash
    from routing.idempotency import (
        begin_idempotent_request,
        complete_idempotent_request,
        fail_idempotent_request,
    )
    from routing.polyline_codec import polyline_to_coords_dicts
    from routing.service import optimize_route_order
    from routing.types import RoutingError

    motoboy_id = user.motoboy_id
    sub_base = user.sub_base
    if not sub_base:
        raise HTTPException(status_code=403, detail="Sub-base não definida.")

    delivery_ids = list(dict.fromkeys(int(i) for i in body.delivery_ids))
    exigir_confirmacao_saidas(db, sub_base=sub_base, saida_ids=delivery_ids)

    idem_key = (request.headers.get("Idempotency-Key") or "").strip() or None
    idem_row = None

    if idem_key:
        action, cached, idem_row = begin_idempotent_request(
            db,
            sub_base=sub_base,
            motoboy_id=int(motoboy_id),
            idempotency_key=idem_key,
        )
        if action == "replay" and cached:
            try:
                return RotasOtimizarOut(**cached)
            except Exception:
                # payload antigo / campos extras — filtra
                allowed = set(getattr(RotasOtimizarOut, "model_fields", getattr(RotasOtimizarOut, "__fields__", {})).keys())
                return RotasOtimizarOut(**{k: v for k, v in cached.items() if k in allowed})
        if action == "in_progress":
            raise HTTPException(
                status_code=409,
                detail={"code": "OPTIMIZATION_IN_PROGRESS", "message": "Otimização já em andamento."},
            )

    if len(delivery_ids) > 100:
        raise HTTPException(status_code=400, detail="Máximo de 100 entregas por otimização.")

    rows = db.scalars(
        select(Saida).where(
            Saida.id_saida.in_(delivery_ids),
            Saida.sub_base == sub_base,
            Saida.motoboy_id == motoboy_id,
            Saida.status.in_(_STATUS_PENDENTE_MOBILE),
        )
    ).all()
    found_ids = {int(s.id_saida) for s in rows}
    if len(found_ids) != len(delivery_ids):
        if idem_row is not None:
            fail_idempotent_request(db, idem_row, error={"code": "INVALID_DELIVERIES"})
        raise HTTPException(
            status_code=422,
            detail="Um ou mais pedidos são inválidos ou não pertencem ao motoboy.",
        )
    if not rows:
        if idem_row is not None:
            fail_idempotent_request(db, idem_row, error={"code": "EMPTY"})
        raise HTTPException(status_code=400, detail="Nenhuma entrega válida para otimização.")

    from route_stops import build_route_stops, expand_stop_order

    details_map = _carregar_details_por_saida_ids(db, delivery_ids)
    stops = build_route_stops(delivery_ids, details_map)

    com_coord: List[RoutePoint] = []
    sem_coordenadas: List[int] = []
    stops_with_coords = 0
    stops_without_coords = 0
    stop_repr_ids: List[int] = []

    for stop in stops:
        if stop.has_coords:
            stops_with_coords += 1
            com_coord.append((stop.representative_id, stop.lat, stop.lon))
            stop_repr_ids.append(stop.representative_id)
        else:
            stops_without_coords += 1
            sem_coordenadas.extend(stop.delivery_ids)

    logging.getLogger(__name__).info(
        "rotas_otimizar: %s entregas → %s paradas (%s com coords, %s sem), %s entregas sem coordenadas",
        len(delivery_ids),
        len(stops),
        stops_with_coords,
        stops_without_coords,
        len(sem_coordenadas),
    )

    start: Optional[StartPoint] = None
    if body.start is not None:
        start = (float(body.start.latitude), float(body.start.longitude))
    end: Optional[StartPoint] = None
    if body.end is not None:
        end = (float(body.end.latitude), float(body.end.longitude))

    opt_provider = get_optimization_provider()
    geom_provider_flag = get_geometry_provider()
    priority_payload = None
    if body.priority is not None:
        priority_payload = {
            "type": body.priority.type,
            "value": body.priority.value,
            "id_saida": body.priority.id_saida,
        }
    input_hash = optimization_input_hash(
        optimization_provider=opt_provider,
        geometry_provider=geom_provider_flag,
        delivery_ids=delivery_ids,
        stop_representative_ids=stop_repr_ids,
        start=start,
        end=end,
        priority=priority_payload,
        cost_objective=get_google_cost_objective(),
    )

    if not com_coord:
        ordem_result = list(sem_coordenadas)
        rota = _upsert_rota_preparando(
            db,
            motoboy_id=int(motoboy_id),
            sub_base=sub_base,
            ref_date=_hoje_operacional(),
            ordem=ordem_result,
            optimization_mode="nearest_fallback",
            optimization_input_hash=input_hash,
        )
        out = RotasOtimizarOut(
            ordem=ordem_result,
            modo="nearest_fallback",
            optimization_mode="nearest_fallback",
            sem_coordenadas=sem_coordenadas,
            distancia_total_m=None,
            duracao_total_s=None,
            geometry_provider=None,
            geometry_status=getattr(rota, "geometry_status", None) or "missing",
            route_revision=int(getattr(rota, "route_revision", 0) or 0),
            rota_id=str(rota.id),
        )
        if idem_row is not None:
            payload = out.model_dump() if hasattr(out, "model_dump") else out.dict()
            complete_idempotent_request(
                db, idem_row, response=payload, route_id=rota.id, route_revision=out.route_revision
            )
        return out

    stop_penalties = None
    if body.priority is not None:
        from geocode_utils import SOFT_PRIORITY_PENALTY_M

        saida_by_id = {int(s.id_saida): s for s in rows}
        stop_penalties = {}
        prio = body.priority
        if prio.type == "service" and prio.value:
            target = str(prio.value).strip()
            if target not in ("Shopee", "Flex", "Avulso"):
                raise HTTPException(status_code=422, detail="Serviço de prioridade inválido.")
            for stop in stops:
                if not stop.has_coords:
                    continue
                matched = any(
                    _servico_tipo(saida_by_id[d].servico) == target
                    for d in stop.delivery_ids
                    if d in saida_by_id
                )
                stop_penalties[stop.representative_id] = 0.0 if matched else SOFT_PRIORITY_PENALTY_M
        elif prio.type == "delivery" and prio.id_saida is not None:
            target_id = int(prio.id_saida)
            if target_id not in found_ids:
                raise HTTPException(status_code=422, detail="Pacote de prioridade não está na rota.")
            for stop in stops:
                if not stop.has_coords:
                    continue
                matched = target_id in stop.delivery_ids
                stop_penalties[stop.representative_id] = 0.0 if matched else SOFT_PRIORITY_PENALTY_M
        else:
            raise HTTPException(status_code=422, detail="Prioridade inválida.")

    try:
        result = optimize_route_order(
            com_coord, start=start, end=end, stop_penalties=stop_penalties
        )
    except RoutingError as err:
        if idem_row is not None:
            fail_idempotent_request(db, idem_row, error={"code": err.code, "message": err.message})
        raise HTTPException(
            status_code=err.http_status,
            detail={"code": err.code, "message": err.message},
        )

    ordem_otimizada = list(result.ordem or [])
    ordem_expandida = expand_stop_order(ordem_otimizada, stops)
    ordem_final = ordem_expandida + sem_coordenadas

    poly = result.polyline_encoded
    dist_m = result.distancia_total_m
    dur_s = result.duracao_total_s
    geom_provider = "google" if poly and result.optimization_mode == "google" else None
    discard_vehicle_polyline = False
    # Soft / osrm sem polyline no backend: geometry fica missing/stale; mobile legado usa OSRM Route
    if result.optimization_mode == "osrm":
        geom_provider = None
    elif result.optimization_mode == "google" and geom_provider_flag == "google":
        from routing.google_route_optimization import resolve_map_polyline_after_optimize

        id_to_point = {p[0]: p for p in com_coord}
        ordered_points = [id_to_point[sid] for sid in ordem_otimizada if sid in id_to_point]
        had_vehicle_endpoints = start is not None or end is not None
        map_geom = resolve_map_polyline_after_optimize(
            ordered_points,
            had_vehicle_endpoints=had_vehicle_endpoints,
            optimize_polyline=poly,
            optimize_dist_m=dist_m,
            optimize_dur_s=dur_s,
        )
        if map_geom.ok and map_geom.polyline_encoded:
            poly = map_geom.polyline_encoded
            geom_provider = "google"
            if map_geom.distancia_total_m is not None:
                dist_m = map_geom.distancia_total_m
            if map_geom.duracao_total_s is not None:
                dur_s = map_geom.duracao_total_s
        elif had_vehicle_endpoints:
            poly = None
            geom_provider = "google"
            discard_vehicle_polyline = True

    rota = _upsert_rota_preparando(
        db,
        motoboy_id=int(motoboy_id),
        sub_base=sub_base,
        ref_date=_hoje_operacional(),
        ordem=ordem_final,
        optimization_mode=result.optimization_mode,
        optimization_input_hash=input_hash,
        distancia_total_m=dist_m,
        duracao_total_s=dur_s,
        polyline_encoded=poly,
        geometry_provider=geom_provider,
    )
    if discard_vehicle_polyline:
        rota.polyline_encoded = None
        rota.geometry_provider = "google"
        rota.geometry_status = "failed"
        rota.geometry_order_hash = None
        db.commit()
        db.refresh(rota)

    # Se priority_soft + geometry google: geometria via refresh (endpoint dedicado / pós-POC)
    geom = geometry_payload_for_api(rota)
    out = RotasOtimizarOut(
        ordem=ordem_final,
        modo=result.optimization_mode,
        optimization_mode=result.optimization_mode,
        sem_coordenadas=sem_coordenadas,
        distancia_total_m=dist_m,
        duracao_total_s=dur_s,
        geometry_provider=geom.get("geometry_provider"),
        geometry_status=geom.get("geometry_status"),
        route_revision=int(getattr(rota, "route_revision", 0) or 0),
        polyline_encoded=geom.get("polyline_encoded"),
        polyline_coords=geom.get("polyline_coords")
        or (polyline_to_coords_dicts(poly) if poly and geom.get("geometry_status") == "valid" else None),
        rota_id=str(rota.id),
    )
    if idem_row is not None:
        payload = out.model_dump() if hasattr(out, "model_dump") else out.dict()
        complete_idempotent_request(
            db,
            idem_row,
            response=payload,
            route_id=rota.id,
            route_revision=out.route_revision,
        )
    return out


# ============================================================
# POST /mobile/rotas/iniciar
# ============================================================
@router.post("/rotas/iniciar", response_model=RotasIniciarOut)
def rotas_iniciar(
    body: RotasIniciarBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """Cria rota ativa com a ordem enviada. Atualiza saidas para EM_ROTA e persiste a rota."""
    motoboy_id = user.motoboy_id
    sub_base = user.sub_base
    if not sub_base:
        raise HTTPException(status_code=403, detail="Sub-base não definida.")

    ids = body.ordem
    exigir_confirmacao_saidas(db, sub_base=sub_base, saida_ids=ids)
    result = db.execute(
        select(Saida).where(
            Saida.id_saida.in_(ids),
            Saida.sub_base == sub_base,
            Saida.motoboy_id == motoboy_id,
            Saida.status.in_(_STATUS_INICIAR_ROTA),
        )
    )
    rows = result.scalars().all()
    if len(rows) != len(ids):
        raise HTTPException(
            status_code=400,
            detail="Alguma entrega não pertence ao motoboy ou não está disponível para rota.",
        )
    fluxo = fluxo_confirmacao_ativo(db, sub_base)
    for s in rows:
        status_antes = s.status
        s.status = STATUS_EM_ROTA
        if status_antes == STATUS_SAIU_PARA_ENTREGA or normalizar_status_saida(status_antes) == "saiu":
            db.add(
                SaidaHistorico(
                    id_saida=s.id_saida,
                    evento="rota_iniciada" if fluxo else "em_rota",
                    status_anterior=status_antes,
                    status_novo=STATUS_EM_ROTA,
                    user_id=user.id,
                )
            )

    # Com a flag ligada a conferência já nasceu na sessão. Iniciar a rota não gera Reconferir.
    if not fluxo:
        _upsert_conferencia_motoboy_iniciar(
            db,
            user=user,
            sub_base=sub_base,
            motoboy_id=int(motoboy_id),
            qtd=len(rows),
        )

    hoje = _hoje_operacional()
    now = datetime.utcnow()
    existing = _find_open_rota(db, motoboy_id=int(motoboy_id), sub_base=sub_base, ref_date=hoje)
    if existing and existing.status == "preparando":
        existing.status = "ativa"
        existing.ordem_json = json.dumps(ids)
        existing.parada_atual = 0
        existing.iniciado_em = now
        existing.updated_at = now
        existing.sub_base = sub_base
        db.commit()
        db.refresh(existing)
        return RotasIniciarOut(rota_id=str(existing.id))

    if existing and existing.status == "ativa":
        existing.ordem_json = json.dumps(ids)
        existing.updated_at = now
        db.commit()
        db.refresh(existing)
        return RotasIniciarOut(rota_id=str(existing.id))

    rota = RotasMotoboy(
        motoboy_id=motoboy_id,
        sub_base=sub_base,
        data=hoje,
        status="ativa",
        ordem_json=json.dumps(ids),
        parada_atual=0,
        iniciado_em=now,
        updated_at=now,
    )
    db.add(rota)
    db.commit()
    db.refresh(rota)
    return RotasIniciarOut(rota_id=str(rota.id))


# ============================================================
# GET /mobile/rota-carga-eventos
# ============================================================
@router.get("/rota-carga-eventos")
def listar_rota_carga_eventos(
    data: Optional[str] = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """Histórico do dia: pedidos que entraram ou saíram após o início da entrega."""
    motoboy_id = user.motoboy_id
    sub_base = user.sub_base
    if not motoboy_id or not sub_base:
        raise HTTPException(status_code=403, detail="Sub-base não definida.")
    if data:
        try:
            dia = date.fromisoformat(data.strip())
        except ValueError:
            dia = _hoje_operacional()
    else:
        dia = _hoje_operacional()
    from rota_carga_aviso_service import listar_eventos_dia

    itens = listar_eventos_dia(
        db,
        motoboy_id=int(motoboy_id),
        sub_base=sub_base,
        dia=dia,
        limit=limit,
    )
    return {"data_ref": dia.isoformat(), "itens": itens}


# ============================================================
# GET /mobile/rotas/ativa
# ============================================================
@router.get("/rotas/ativa", response_model=RotasAtivaOut)
def rotas_ativa(
    data: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """Retorna estado unificado da rota do motoboy (ativa > preparando > sem_rota)."""
    motoboy_id = user.motoboy_id
    sub_base = user.sub_base
    if not sub_base:
        raise HTTPException(status_code=403, detail="Sub-base não definida.")
    if data:
        try:
            hoje = date.fromisoformat(data.strip())
        except ValueError:
            hoje = _hoje_operacional()
    else:
        hoje = _hoje_operacional()

    from saida_transferencia_service import pendentes_resumo_origem

    pendencias = pendentes_resumo_origem(
        db, motoboy_id=int(motoboy_id), sub_base=sub_base
    )

    def _with_pendencias(payload: dict) -> RotasAtivaOut:
        payload = dict(payload)
        payload["transferencias_pendentes"] = pendencias
        return RotasAtivaOut(**payload)

    rota = _find_open_rota(db, motoboy_id=int(motoboy_id), sub_base=sub_base, ref_date=hoje)
    if not rota:
        return _with_pendencias(
            build_rotas_ativa_out(
                None, sub_base=sub_base, motoboy_id=int(motoboy_id), data_iso=hoje.isoformat()
            )
        )

    if map_rota_to_api_status(rota) == API_STATUS_EM_ENTREGA:
        if not refresh_active_route_if_stale(db, rota):
            return _with_pendencias(
                build_rotas_ativa_out(
                    None, sub_base=sub_base, motoboy_id=int(motoboy_id), data_iso=hoje.isoformat()
                )
            )
        ordem = json.loads(rota.ordem_json) if isinstance(rota.ordem_json, str) else rota.ordem_json
        if not isinstance(ordem, list):
            ordem = []
        if len(ordem) > 0 and rota.parada_atual >= len(ordem):
            return _with_pendencias(
                build_rotas_ativa_out(
                    None, sub_base=sub_base, motoboy_id=int(motoboy_id), data_iso=hoje.isoformat()
                )
            )
        return _with_pendencias(
            build_rotas_ativa_out(
                rota,
                sub_base=sub_base,
                motoboy_id=int(motoboy_id),
                data_iso=hoje.isoformat(),
                ordem=ordem,
            )
        )

    ordem = json.loads(rota.ordem_json) if isinstance(rota.ordem_json, str) else rota.ordem_json
    if not isinstance(ordem, list):
        ordem = []
    return _with_pendencias(
        build_rotas_ativa_out(
            rota,
            sub_base=sub_base,
            motoboy_id=int(motoboy_id),
            data_iso=hoje.isoformat(),
            ordem=ordem,
        )
    )


# ============================================================
# POST /mobile/rotas/{id}/avancar
# ============================================================
@router.post("/rotas/{rota_id}/avancar", response_model=RotasAvancarOut)
def rotas_avancar(
    rota_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """Incrementa parada_atual da rota. A rota deve pertencer ao motoboy e estar ativa."""
    motoboy_id = user.motoboy_id
    rota = db.get(RotasMotoboy, rota_id)
    if not rota or rota.motoboy_id != motoboy_id:
        raise HTTPException(status_code=404, detail="Rota não encontrada.")
    if rota.status != "ativa":
        raise HTTPException(status_code=400, detail="Rota não está ativa.")
    rota.parada_atual = rota.parada_atual + 1
    db.commit()
    db.refresh(rota)
    return RotasAvancarOut(parada_atual=rota.parada_atual)


# ============================================================
# PUT /mobile/rotas/{id}/ordem
# ============================================================
@router.put("/rotas/{rota_id}/ordem", response_model=RotasOrdemOut)
def rotas_atualizar_ordem(
    rota_id: int,
    body: RotasOrdemBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
    x_route_updated_at: Optional[str] = Header(None, alias="X-Route-Updated-At"),
):
    """Atualiza a ordem das entregas na rota (ativa ou preparando). Paradas já concluídas não podem mudar."""
    motoboy_id = user.motoboy_id
    rota = db.get(RotasMotoboy, rota_id)
    if not rota or rota.motoboy_id != motoboy_id:
        raise HTTPException(status_code=404, detail="Rota não encontrada.")
    if rota.status not in ("ativa", "preparando"):
        raise HTTPException(status_code=400, detail="Rota não está aberta.")

    client_ts = _parse_route_updated_at_header(x_route_updated_at)
    server_ts = _rota_updated_at(rota)
    if client_ts and server_ts and client_ts < server_ts:
        ordem_srv = json.loads(rota.ordem_json) if isinstance(rota.ordem_json, str) else rota.ordem_json
        if not isinstance(ordem_srv, list):
            ordem_srv = []
        payload = build_rotas_ativa_out(
            rota,
            sub_base=user.sub_base or rota.sub_base or "",
            motoboy_id=int(motoboy_id),
            data_iso=rota.data.isoformat() if rota.data else _hoje_operacional().isoformat(),
            ordem=ordem_srv,
        )
        return JSONResponse(
            status_code=409,
            content={"code": "ROTA_DESATUALIZADA", "rota": payload},
        )

    ordem_atual = json.loads(rota.ordem_json) if isinstance(rota.ordem_json, str) else rota.ordem_json
    if not isinstance(ordem_atual, list):
        ordem_atual = []

    nova_ordem = body.ordem
    if set(nova_ordem) != set(ordem_atual):
        raise HTTPException(
            status_code=400,
            detail="A nova ordem deve conter exatamente as mesmas entregas da rota.",
        )

    parada_atual = rota.parada_atual or 0
    if rota.status == "ativa" and ordem_atual[:parada_atual] != nova_ordem[:parada_atual]:
        raise HTTPException(
            status_code=400,
            detail="Não é possível alterar a ordem das paradas já concluídas.",
        )

    rota.ordem_json = json.dumps(nova_ordem)
    rota.updated_at = datetime.utcnow()
    rev = int(getattr(rota, "route_revision", 0) or 0) + 1
    rota.route_revision = rev
    rota.geometry_status = "stale"
    # Polyline antiga deixa de ser servida (geometry_payload_for_api exige hash match + valid)
    db.commit()
    db.refresh(rota)
    return RotasOrdemOut(
        ordem=nova_ordem,
        parada_atual=parada_atual,
        route_revision=rev,
        geometry_status=getattr(rota, "geometry_status", None),
    )


# ============================================================
# POST /mobile/rotas/{id}/geometry/refresh
# ============================================================
@router.post("/rotas/{rota_id}/geometry/refresh", response_model=RotasGeometryRefreshOut)
def rotas_geometry_refresh(
    rota_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """
    Regenera polyline para a ordem atual (refreshDetailsRoutes quando geometry=google).
    Usa CAS de revision/hash — resposta atrasada é descartada.
    """
    from routing.config import get_geometry_provider
    from routing.geometry_cas import (
        capture_geometry_cas_token,
        parse_ordem_json,
        try_persist_geometry_cas,
    )
    from routing.hashes import order_hash
    from routing.polyline_codec import polyline_to_coords_dicts
    from routing.types import RoutingError

    motoboy_id = user.motoboy_id
    sub_base = user.sub_base
    rota = db.get(RotasMotoboy, rota_id)
    if not rota or rota.motoboy_id != motoboy_id:
        raise HTTPException(status_code=404, detail="Rota não encontrada.")
    if sub_base and getattr(rota, "sub_base", None) and rota.sub_base != sub_base:
        raise HTTPException(status_code=404, detail="Rota não encontrada.")
    if rota.status not in ("ativa", "preparando"):
        raise HTTPException(status_code=400, detail="Rota não está aberta.")

    ordem = parse_ordem_json(rota.ordem_json)
    expected_rev, expected_hash = capture_geometry_cas_token(rota)

    if get_geometry_provider() != "google":
        # Com geometry=osrm o mobile continua desenhando via OSRM local.
        rota.geometry_status = "missing"
        rota.geometry_provider = "osrm"
        db.commit()
        return RotasGeometryRefreshOut(
            ok=True,
            route_revision=expected_rev,
            geometry_status="missing",
            geometry_provider="osrm",
            message="Geometria delegada ao cliente OSRM (ROUTING_GEOMETRY_PROVIDER=osrm).",
        )

    details_map = _carregar_details_por_saida_ids(db, ordem)
    from route_stops import build_route_stops

    stops = build_route_stops(ordem, details_map)
    points = []
    for stop in stops:
        if stop.has_coords:
            points.append((stop.representative_id, float(stop.lat), float(stop.lon)))

    if len(points) < 1:
        rota.geometry_status = "failed"
        db.commit()
        return RotasGeometryRefreshOut(
            ok=False,
            route_revision=expected_rev,
            geometry_status="failed",
            message="Sem coordenadas para gerar geometria.",
        )

    try:
        from routing.google_route_optimization import refresh_geometry_google

        geom = refresh_geometry_google(points)
    except RoutingError as err:
        rota.geometry_status = "failed"
        db.commit()
        raise HTTPException(
            status_code=err.http_status,
            detail={"code": err.code, "message": err.message},
        )

    if not geom.ok or not geom.polyline_encoded:
        rota.geometry_status = "failed"
        db.commit()
        return RotasGeometryRefreshOut(
            ok=False,
            route_revision=expected_rev,
            geometry_status="failed",
            message=geom.error_code or "Falha ao gerar geometria.",
        )

    applied = try_persist_geometry_cas(
        db,
        rota_id=int(rota.id),
        expected_route_revision=expected_rev,
        expected_geometry_order_hash=expected_hash,
        polyline_encoded=geom.polyline_encoded,
        geometry_provider="google",
        distancia_total_m=geom.distancia_total_m,
        duracao_total_s=geom.duracao_total_s,
    )
    if not applied:
        return RotasGeometryRefreshOut(
            ok=False,
            discarded=True,
            route_revision=expected_rev,
            geometry_status="stale",
            message="Resposta de geometria descartada (rota alterada concurrentemente).",
        )

    db.refresh(rota)
    return RotasGeometryRefreshOut(
        ok=True,
        route_revision=int(getattr(rota, "route_revision", 0) or 0),
        geometry_status="valid",
        geometry_provider="google",
        polyline_encoded=geom.polyline_encoded,
        polyline_coords=polyline_to_coords_dicts(geom.polyline_encoded),
        distancia_total_m=geom.distancia_total_m,
        duracao_total_s=geom.duracao_total_s,
    )


# ============================================================
# POST /mobile/rotas/{id}/finalizar
# ============================================================
@router.post("/rotas/{rota_id}/finalizar", status_code=204)
def rotas_finalizar(
    rota_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """Marca a rota como finalizada. Após commit, GET /rotas/ativa não a retorna (filtro status=ativa)."""
    motoboy_id = user.motoboy_id
    rota = db.get(RotasMotoboy, rota_id)
    if not rota or rota.motoboy_id != motoboy_id:
        raise HTTPException(status_code=404, detail="Rota não encontrada.")
    if rota.status != "ativa":
        raise HTTPException(status_code=400, detail="Rota não está ativa.")
    rota.status = "finalizada"
    rota.finalizado_em = datetime.utcnow()
    rota.updated_at = datetime.utcnow()
    db.commit()


# ============================================================
# POST /mobile/rotas/{id}/cancelar
# ============================================================
@router.post("/rotas/{rota_id}/cancelar", status_code=204)
def rotas_cancelar(
    rota_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """Cancela rota aberta (preparando ou ativa) antes de recriar otimização."""
    motoboy_id = user.motoboy_id
    sub_base = user.sub_base
    rota = db.get(RotasMotoboy, rota_id)
    if not rota or rota.motoboy_id != motoboy_id:
        raise HTTPException(status_code=404, detail="Rota não encontrada.")
    if rota.status not in ("ativa", "preparando"):
        raise HTTPException(status_code=400, detail="Rota não está aberta.")
    if sub_base and (rota.sub_base or "") != sub_base:
        raise HTTPException(status_code=404, detail="Rota não encontrada.")

    ordem_ids: List[int] = []
    raw_ordem = getattr(rota, "ordem_json", None)
    if isinstance(raw_ordem, list):
        for item in raw_ordem:
            try:
                ordem_ids.append(int(item))
            except (TypeError, ValueError):
                continue
    elif isinstance(raw_ordem, str) and raw_ordem.strip():
        try:
            parsed = json.loads(raw_ordem)
            if isinstance(parsed, list):
                for item in parsed:
                    try:
                        ordem_ids.append(int(item))
                    except (TypeError, ValueError):
                        continue
        except Exception:
            ordem_ids = []

    if ordem_ids:
        q_saidas = select(Saida).where(
            Saida.id_saida.in_(ordem_ids),
            Saida.motoboy_id == motoboy_id,
            Saida.status == STATUS_EM_ROTA,
        )
        if sub_base:
            q_saidas = q_saidas.where(Saida.sub_base == sub_base)
        rows = db.scalars(q_saidas).all()
        for s in rows:
            status_anterior = s.status
            s.status = STATUS_SAIU_PARA_ENTREGA
            db.add(
                SaidaHistorico(
                    id_saida=s.id_saida,
                    evento="rota_cancelada",
                    status_anterior=status_anterior,
                    status_novo=STATUS_SAIU_PARA_ENTREGA,
                    motoboy_id_anterior=motoboy_id,
                    motoboy_id_novo=motoboy_id,
                    user_id=getattr(user, "id", None),
                )
            )

    rota.status = "cancelada"
    rota.finalizado_em = datetime.utcnow()
    rota.updated_at = datetime.utcnow()
    db.commit()


# ============================================================
# GET /mobile/rotas/{id}/resumo
# ============================================================
@router.get("/rotas/{rota_id}/resumo", response_model=RotasResumoOut)
def rotas_resumo(
    rota_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """Resumo operacional e financeiro de uma rota (ativa ou finalizada)."""
    motoboy_id = user.motoboy_id
    sub_base = user.sub_base
    if not sub_base:
        raise HTTPException(status_code=403, detail="Sub-base não definida.")
    rota = db.get(RotasMotoboy, rota_id)
    if not rota or rota.motoboy_id != motoboy_id:
        raise HTTPException(status_code=404, detail="Rota não encontrada.")
    if rota.status not in ("ativa", "finalizada"):
        raise HTTPException(status_code=400, detail="Rota indisponível para resumo.")
    return _resumo_rota_motoboy(db, rota=rota, sub_base=sub_base, motoboy_id=motoboy_id)


# ============================================================
# GET /mobile/entrega/{id}
# ============================================================
@router.get("/entrega/{id_saida}", response_model=EntregaListItem)
def detalhe_entrega(
    id_saida: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor_optional_operacional),
):
    """Detalhe de uma entrega para o app (motoboy dono ou staff na sub_base)."""
    role = _role_int(user)
    if role == 4:
        s = _get_saida_for_motoboy(db, id_saida, user.motoboy_id, user.sub_base)
    else:
        s = db.get(Saida, id_saida)
        if not s or (s.sub_base or "").strip() != (user.sub_base or "").strip():
            raise HTTPException(status_code=404, detail="Entrega não encontrada.")
    detail = _get_detail_for_saida(db, s.id_saida)
    ocorrencia_map = _carregar_data_hora_ocorrencia_map(db, [id_saida])
    item = _saida_to_item(s, detail, data_hora_ocorrencia=ocorrencia_map.get(id_saida), db=db)
    _enrich_datas_detalhe(db, s, item)
    if user.sub_base:
        _enriquecer_codigo_exibicao_entregas(db, sub_base=user.sub_base, items=[item])
    return item


# ============================================================
# GET /mobile/entrega/{id}/historico
# ============================================================
@router.get("/entrega/{id_saida}/historico", response_model=List[EntregaHistoricoItemOut])
def historico_entrega(
    id_saida: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor_optional_operacional),
):
    """Linha do tempo da entrega (escopo motoboy dono ou staff na sub_base)."""
    role = _role_int(user)
    if role == 4:
        _get_saida_for_motoboy(db, id_saida, user.motoboy_id, user.sub_base)
    else:
        s = db.get(Saida, id_saida)
        if not s or (s.sub_base or "").strip() != (user.sub_base or "").strip():
            raise HTTPException(status_code=404, detail="Entrega não encontrada.")
    items = listar_historico_saida(db, id_saida)
    return projetar_historico_mobile(items)


# ============================================================
# GET /mobile/enderecos/cidades-operacao
# ============================================================
class CidadeOperacaoOut(BaseModel):
    cidade: str
    estado: str = ""
    peso: int = 0


class CidadesOperacaoResponse(BaseModel):
    cidades: List[CidadeOperacaoOut]


@router.get("/enderecos/cidades-operacao", response_model=CidadesOperacaoResponse)
def listar_cidades_operacao(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """Top cidades da sub_base do motoboy (endereços conhecidos / histórico filtrado)."""
    from models import EnderecoConhecido

    sub_base = (user.sub_base or "").strip()
    if not sub_base:
        return CidadesOperacaoResponse(cidades=[])

    rows = db.execute(
        select(
            EnderecoConhecido.cidade,
            EnderecoConhecido.estado,
            func.sum(EnderecoConhecido.qtd_utilizacoes).label("peso"),
        )
        .where(EnderecoConhecido.sub_base == sub_base)
        .group_by(EnderecoConhecido.cidade, EnderecoConhecido.estado)
        .order_by(func.sum(EnderecoConhecido.qtd_utilizacoes).desc())
        .limit(5)
    ).all()

    if not rows:
        rows = db.execute(
            select(
                SaidaDetail.dest_cidade,
                SaidaDetail.dest_estado,
                func.count().label("peso"),
            )
            .join(Saida, Saida.id_saida == SaidaDetail.id_saida)
            .where(
                Saida.sub_base == sub_base,
                SaidaDetail.dest_cidade.isnot(None),
            )
            .group_by(SaidaDetail.dest_cidade, SaidaDetail.dest_estado)
            .order_by(func.count().desc())
            .limit(5)
        ).all()

    cidades: List[CidadeOperacaoOut] = []
    seen = set()
    for cidade, estado, peso in rows:
        nome = (cidade or "").strip()
        if not nome:
            continue
        key = nome.casefold()
        if key in seen:
            continue
        seen.add(key)
        cidades.append(
            CidadeOperacaoOut(
                cidade=nome,
                estado=(estado or "").strip().upper()[:2],
                peso=int(peso or 0),
            )
        )
    return CidadesOperacaoResponse(cidades=cidades)


# ============================================================
# POST /mobile/enderecos/sugestoes
# ============================================================
@router.post("/enderecos/sugestoes", response_model=EnderecoSugestoesResponse)
def buscar_sugestoes_endereco(
    body: EnderecoSugestoesBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    from smart_address_search import SmartAddressSearch

    hints = body.hints.model_dump() if body.hints else {}
    try:
        result = SmartAddressSearch().search(
            db=db,
            query=body.query,
            sub_base=user.sub_base or "",
            motoboy_id=user.motoboy_id,
            latitude=body.latitude,
            longitude=body.longitude,
            hints=hints,
            limit=body.limit,
            session_token=body.session_token,
        )
    except Exception:
        db_rollback_safe(db)
        logging.getLogger(__name__).exception(
            "sugestoes_endpoint_degraded sub_base=%s", user.sub_base
        )
        result = {"suggestions": [], "did_you_mean": None, "used_google": False}
    suggestions = [EnderecoSugestaoOut(**s) for s in result.get("suggestions", [])]
    return EnderecoSugestoesResponse(
        suggestions=suggestions,
        did_you_mean=result.get("did_you_mean"),
        used_google=bool(result.get("used_google")),
    )


# ============================================================
# POST /mobile/enderecos/place-details
# ============================================================
@router.post("/enderecos/place-details", response_model=PlaceDetailsResponse)
def resolver_place_details(
    body: PlaceDetailsBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    from smart_address_search import SmartAddressSearch

    hints = body.hints.model_dump() if body.hints else {}
    suggestion = SmartAddressSearch().resolve_place_details(
        db=db,
        place_id=body.place_id,
        sub_base=user.sub_base or "",
        motoboy_id=user.motoboy_id,
        query=body.query or "",
        latitude=body.latitude,
        longitude=body.longitude,
        hints=hints,
        session_token=body.session_token,
    )
    if not suggestion:
        return PlaceDetailsResponse(suggestion=None)
    return PlaceDetailsResponse(suggestion=EnderecoSugestaoOut(**suggestion))


# ============================================================
# PUT /mobile/entrega/{id_saida}/endereco
# ============================================================
SUGGESTION_ORIGINS = frozenset({"suggestion", "autocomplete", "google_places"})
REVALIDATE_COORDS_DISTANCE_M = 100.0

PRECISION_RANK = {"approx": 0, "street": 1, "rooftop": 2}


def _precision_rank(precision: Optional[str]) -> int:
    return PRECISION_RANK.get((precision or "").strip().lower(), -1)


def _should_replace_client_coords(
    *,
    origem: str,
    client_precision: Optional[str],
    dist_m: float,
    server_precision: str,
) -> bool:
    """Só substitui coords do cliente por resultado strict validado (cidade/estado/CEP conferidos)."""
    # Nunca rebaixa rooftop (mapa / google_places / qualquer origem).
    if _precision_rank(client_precision) >= _precision_rank("rooftop"):
        return False
    # Pin manual: não move o marcador; upgrade de metadado fica em _try_upgrade_from_strict.
    if origem == "mapa":
        return False
    # Servidor claramente melhor (ex.: Google rooftop vs Nominatim/street do Places)
    if _precision_rank(server_precision) > _precision_rank(client_precision):
        return True
    if dist_m <= REVALIDATE_COORDS_DISTANCE_M:
        return False
    return _precision_rank(server_precision) >= _precision_rank(client_precision)


def _try_upgrade_from_strict(
    *,
    body: "EnderecoBody",
    db: Session,
    lat: float,
    lon: float,
    coord_precision: Optional[str],
    origem: str,
) -> Optional[Tuple[float, float, str, str, float]]:
    """Tenta melhorar coords fracas do cliente com geocode strict (Google quando habilitado)."""
    if origem in ("google_places", "mapa") and coord_precision == "rooftop":
        return None
    if _precision_rank(coord_precision) >= _precision_rank("rooftop"):
        return None
    strict = geocode_address_strict(
        rua=body.rua,
        numero=body.numero,
        bairro=body.bairro,
        cidade=body.cidade,
        estado=body.estado,
        cep=body.cep,
        db=db,
    )
    if not strict:
        return None
    s_lat, s_lon, s_prec, s_source, s_score = strict
    dist_m = haversine_m(lat, lon, s_lat, s_lon)
    if _should_replace_client_coords(
        origem=origem,
        client_precision=coord_precision,
        dist_m=dist_m,
        server_precision=s_prec,
    ):
        return s_lat, s_lon, s_prec, s_source, s_score
    if (
        s_prec == "rooftop"
        and dist_m <= REVALIDATE_COORDS_DISTANCE_M
        and _precision_rank(coord_precision) < _precision_rank("rooftop")
    ):
        # Mantém pin do cliente se já está perto, só promove metadado
        return lat, lon, "rooftop", s_source, s_score
    return None


@router.put("/entrega/{id_saida}/endereco", response_model=EntregaListItem)
def atualizar_endereco(
    id_saida: int,
    body: EnderecoBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """Atualiza endereço da entrega (SaidaDetail). Cria detail se não existir."""
    s = _get_saida_for_motoboy(db, id_saida, user.motoboy_id, user.sub_base)
    detail = _get_detail_for_saida(db, id_saida)
    origem = (body.origem or "manual").strip().lower()
    if origem not in ("manual", "ocr", "voz", "suggestion", "autocomplete", "mapa", "google_places"):
        origem = "manual"
    parts = [body.rua, body.numero, body.complemento, body.bairro, body.cidade, body.estado, body.cep]
    endereco_formatado = ", ".join(p for p in parts if p)

    log = logging.getLogger(__name__)

    def _valid_client_coords(lat_v: Optional[float], lon_v: Optional[float]) -> bool:
        if lat_v is None or lon_v is None:
            return False
        try:
            lat_f = float(lat_v)
            lon_f = float(lon_v)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(lat_f) or not math.isfinite(lon_f):
            return False
        if lat_f < -90 or lat_f > 90 or lon_f < -180 or lon_f > 180:
            return False
        if lat_f == 0 and lon_f == 0:
            return False
        return True

    lat = body.latitude
    lon = body.longitude
    latlon_from_client = _valid_client_coords(lat, lon)
    geocode_called = False
    coord_precision = (body.coord_precision or "").strip().lower() or None
    if coord_precision not in ("rooftop", "street", "approx"):
        coord_precision = None
    geocode_source = (body.geocode_source or "").strip() or None
    geocode_score = float(body.geocode_score) if body.geocode_score is not None else None
    geocoded_at = None

    if latlon_from_client:
        lat = float(lat)
        lon = float(lon)
        if origem in SUGGESTION_ORIGINS:
            strict = geocode_address_strict(
                rua=body.rua,
                numero=body.numero,
                bairro=body.bairro,
                cidade=body.cidade,
                estado=body.estado,
                cep=body.cep,
                db=db,
            )
            if strict:
                s_lat, s_lon, s_prec, s_source, s_score = strict
                dist_m = haversine_m(lat, lon, s_lat, s_lon)
                if _should_replace_client_coords(
                    origem=origem,
                    client_precision=coord_precision,
                    dist_m=dist_m,
                    server_precision=s_prec,
                ):
                    lat, lon = s_lat, s_lon
                    coord_precision = s_prec
                    geocode_source = s_source
                    geocode_score = s_score
                    geocode_called = True
                    log.info(
                        "endereco_save replaced suggestion coords with strict dist_m=%.0f id_saida=%s",
                        dist_m,
                        id_saida,
                    )
                elif dist_m > REVALIDATE_COORDS_DISTANCE_M:
                    log.warning(
                        "endereco_save kept client coords dist_m=%.0f id_saida=%s origem=%s",
                        dist_m,
                        id_saida,
                        origem,
                    )
                elif s_prec == "rooftop" and _precision_rank(coord_precision) < _precision_rank("rooftop"):
                    # Strict confirmou o número da casa perto das coords do cliente:
                    # mantém coords do cliente, promove precisão.
                    coord_precision = "rooftop"
                    geocode_source = s_source
                    geocode_score = s_score
                    log.info(
                        "endereco_save upgraded precision to rooftop dist_m=%.0f id_saida=%s",
                        dist_m,
                        id_saida,
                    )
                elif coord_precision is None:
                    coord_precision = s_prec if s_prec != "approx" else "street"
            # strict None → manter coords do cliente (nunca degradar por geocode fraco)
        else:
            # manual / ocr / voz / mapa com precisão fraca: tenta upgrade via Google
            upgraded = _try_upgrade_from_strict(
                body=body,
                db=db,
                lat=lat,
                lon=lon,
                coord_precision=coord_precision,
                origem=origem,
            )
            if upgraded:
                lat, lon, coord_precision, geocode_source, geocode_score = upgraded
                geocode_called = True
                log.info(
                    "endereco_save upgraded weak client coords origem=%s precision=%s id_saida=%s",
                    origem,
                    coord_precision,
                    id_saida,
                )
        if coord_precision is None:
            if origem in ("mapa", "google_places"):
                coord_precision = "rooftop"
            elif origem in ("suggestion", "autocomplete"):
                coord_precision = "street"
            else:
                coord_precision = "approx"
        if not geocode_source:
            geocode_source = origem if origem in ("google_places", "mapa") else (body.geocode_source or origem)
        if geocode_score is None and coord_precision == "rooftop":
            geocode_score = 95.0
        elif geocode_score is None and coord_precision == "street":
            geocode_score = 75.0
        geocoded_at = datetime.now()
        log.info(
            "endereco_save latlon_from_client=true origem=%s id_saida=%s geocode_called=%s precision=%s",
            origem,
            id_saida,
            geocode_called,
            coord_precision,
        )
    elif endereco_formatado.strip():
        geocode_called = True
        strict = geocode_address_strict(
            rua=body.rua,
            numero=body.numero,
            bairro=body.bairro,
            cidade=body.cidade,
            estado=body.estado,
            cep=body.cep,
            db=db,
        )
        if strict:
            lat, lon, coord_precision, geocode_source, geocode_score = strict
            geocoded_at = datetime.now()
            log.info(
                "endereco_save strict ok id_saida=%s lat=%s lon=%s precision=%s",
                id_saida,
                lat,
                lon,
                coord_precision,
            )
        else:
            lat, lon = None, None
            coord_precision = None
            geocode_source = None
            geocode_score = None
            log.warning(
                "endereco_save strict rejected coords id_saida=%s endereco=%s",
                id_saida,
                endereco_formatado[:80],
            )
    else:
        log.info(
            "endereco_save latlon_from_client=false origem=%s id_saida=%s geocode_called=false",
            origem,
            id_saida,
        )

    if detail:
        detail.dest_nome = body.destinatario.strip()
        detail.dest_rua = body.rua.strip()
        detail.dest_numero = str(body.numero).strip()
        detail.dest_complemento = (body.complemento or "").strip() or None
        detail.dest_bairro = body.bairro.strip()
        detail.dest_cidade = body.cidade.strip()
        detail.dest_estado = body.estado.strip()
        detail.dest_cep = body.cep.strip()
        detail.endereco_formatado = endereco_formatado
        detail.endereco_origem = origem
        detail.coord_precision = coord_precision
        detail.geocode_source = geocode_source
        detail.geocode_score = geocode_score
        detail.geocoded_at = geocoded_at
        if lat is not None:
            detail.latitude = lat
        else:
            detail.latitude = None
        if lon is not None:
            detail.longitude = lon
        else:
            detail.longitude = None
    else:
        detail = SaidaDetail(
            id_saida=id_saida,
            id_entregador=user.motoboy_id,
            status=s.status or STATUS_EM_ROTA,
            tentativa=1,
            dest_nome=body.destinatario.strip(),
            dest_rua=body.rua.strip(),
            dest_numero=str(body.numero).strip(),
            dest_complemento=(body.complemento or "").strip() or None,
            dest_bairro=body.bairro.strip(),
            dest_cidade=body.cidade.strip(),
            dest_estado=body.estado.strip(),
            dest_cep=body.cep.strip(),
            endereco_formatado=endereco_formatado,
            endereco_origem=origem,
            coord_precision=coord_precision,
            geocode_source=geocode_source,
            geocode_score=geocode_score,
            geocoded_at=geocoded_at,
            latitude=lat,
            longitude=lon,
        )
        db.add(detail)
    db.commit()
    db.refresh(detail)

    if lat is not None and lon is not None:
        try:
            from known_addresses_service import upsert_from_save
            from address_telemetry import log_address_event

            upsert_from_save(
                db,
                sub_base=user.sub_base or "",
                motoboy_id=user.motoboy_id,
                rua=body.rua.strip(),
                numero=str(body.numero).strip(),
                bairro=body.bairro.strip(),
                cidade=body.cidade.strip(),
                estado=body.estado.strip(),
                cep=body.cep.strip(),
                latitude=float(lat),
                longitude=float(lon),
            )
            log_address_event(
                db,
                "address_saved_success",
                user.sub_base,
                user.motoboy_id,
                endereco_formatado,
                {"id_saida": id_saida, "origem": origem},
            )
            bairro_inf = (body.bairro_informado or "").strip()
            bairro_final = body.bairro.strip()
            if bairro_inf and bairro_final:
                from address_ranker import compare_bairro

                if compare_bairro(bairro_inf, bairro_final) == "conflict":
                    log_address_event(
                        db,
                        "bairro_mismatch",
                        user.sub_base,
                        user.motoboy_id,
                        endereco_formatado,
                        {
                            "id_saida": id_saida,
                            "bairro_informado": bairro_inf,
                            "bairro_salvo": bairro_final,
                        },
                    )
            for ev in body.address_events or []:
                ev_name = (ev or "").strip()
                if ev_name in (
                    "bairro_mismatch",
                    "auto_apply_overridden",
                    "suggestion_changed_by_user",
                ):
                    log_address_event(
                        db,
                        ev_name,
                        user.sub_base,
                        user.motoboy_id,
                        endereco_formatado,
                        {"id_saida": id_saida, "origem": origem},
                    )
        except Exception as e:
            log.warning("known_address upsert failed: %s", e)
    else:
        try:
            from address_telemetry import log_address_event

            log_address_event(
                db,
                "address_saved_failure",
                user.sub_base,
                user.motoboy_id,
                endereco_formatado,
                {"id_saida": id_saida, "reason": "no_coords"},
            )
        except Exception:
            pass

    return _saida_to_item(s, detail, db=db)


def _validar_saida_para_finalizacao_lote(
    s: Optional[Saida],
    acao: str,
    motoboy_id: Optional[int],
    sub_base: str,
    *,
    staff: bool = False,
) -> Optional[str]:
    if not s or (s.sub_base or "").strip() != (sub_base or "").strip():
        return "Pedido não encontrado ou não pertence a você"
    # staff=True legado: mesmo critério de titularidade (Motoboy operacional).
    if s.motoboy_id != motoboy_id:
        return "Pedido não encontrado ou não pertence a você"
    status_norm = normalizar_status_saida(s.status)
    if _status_esta_finalizado(status_norm):
        return "Pedido já finalizado"
    if status_norm == STATUS_AUSENTE and acao == "entregue":
        return "Pedido já marcado como ausente"
    if status_norm not in (STATUS_SAIU_PARA_ENTREGA, STATUS_EM_ROTA, "saiu"):
        return "Status não permite finalização"
    return None


def _aplicar_entregue_lote(
    db: Session,
    s: Saida,
    user: User,
    status_anterior: str,
) -> None:
    s.status = STATUS_ENTREGUE
    s.data_hora_entrega = datetime.utcnow()
    db.add(
        SaidaHistorico(
            id_saida=int(s.id_saida),
            evento="entregue_lote",
            status_anterior=status_anterior,
            status_novo=STATUS_ENTREGUE,
            user_id=user.id,
        )
    )


def _aplicar_ausente_lote(
    db: Session,
    s: Saida,
    user: User,
    motivo: MotivoAusencia,
    observacao: Optional[str],
    detail: Optional[SaidaDetail],
    status_anterior: str,
) -> None:
    s.status = STATUS_AUSENTE
    obs = (observacao or "").strip() or None
    tentativa_atual = int(getattr(detail, "tentativa", None) or 1) if detail else 1
    if detail:
        detail.motivo_ocorrencia = motivo.descricao
        detail.observacao_ocorrencia = obs
    else:
        db.add(
            SaidaDetail(
                id_saida=int(s.id_saida),
                id_entregador=_id_entregador_credito(user),
                status=STATUS_AUSENTE,
                motivo_ocorrencia=motivo.descricao,
                observacao_ocorrencia=obs,
            )
        )
    db.add(
        SaidaHistorico(
            id_saida=int(s.id_saida),
            evento="ausente_lote",
            status_anterior=status_anterior,
            status_novo=STATUS_AUSENTE,
            user_id=user.id,
            payload=build_ausencia_historico_payload(
                motivo=motivo.descricao,
                observacao=obs,
                tentativa=tentativa_atual,
            ),
        )
    )


# ============================================================
# POST /mobile/entregas/finalizar-lote
# ============================================================
@router.post("/entregas/finalizar-lote", response_model=FinalizarLoteResponse)
def finalizar_lote(
    body: FinalizarLoteBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """Finaliza pedidos em lote (parcial). Backend valida campos obrigatórios por pedido."""
    import time

    from coleta_recalc_control import defer_recalcular_coleta
    from coletas import recalcular_coleta
    from saida_operacional_pure import classificar_acao_obsoleta

    t0 = time.perf_counter()
    ids_unicos = list(dict.fromkeys(int(i) for i in body.ids))
    fluxo = fluxo_confirmacao_ativo(db, user.sub_base or "")
    candidatas = db.scalars(
        select(Saida).where(
            Saida.id_saida.in_(ids_unicos),
            Saida.sub_base == user.sub_base,
        )
    ).all()
    por_id = {int(s.id_saida): s for s in candidatas}
    obsoletos: List[FinalizarLoteObsoletoOut] = []
    ids_restantes: List[int] = []
    for id_saida in ids_unicos:
        saida = por_id.get(id_saida)
        if saida is None:
            ids_restantes.append(id_saida)
            continue
        if not fluxo:
            ids_restantes.append(id_saida)
            continue
        reason = classificar_acao_obsoleta(
            status=saida.status,
            motoboy_id=saida.motoboy_id,
            ator_motoboy_id=user.motoboy_id,
        )
        if reason and (
            saida.motoboy_id is None
            or int(saida.motoboy_id) != int(user.motoboy_id)
            or reason == "CANCELADO"
        ):
            obsoletos.append(FinalizarLoteObsoletoOut(id_saida=id_saida, reason=reason))
            continue
        ids_restantes.append(id_saida)
    exigir_confirmacao_saidas(db, sub_base=user.sub_base, saida_ids=ids_restantes)
    motivo: Optional[MotivoAusencia] = None
    if body.acao == "ausente":
        if body.motivo_id is None:
            raise HTTPException(status_code=422, detail="motivo_id é obrigatório para ausência em lote.")
        motivo = db.get(MotivoAusencia, body.motivo_id)
        if not motivo or not motivo.ativo:
            raise HTTPException(status_code=422, detail="Motivo de ausência inválido.")
        if motivo.descricao.strip().lower() == "outro" and not (body.observacao or "").strip():
            raise HTTPException(status_code=422, detail="Observação obrigatória quando motivo é 'Outro'.")

    details_map = _carregar_details_por_saida_ids(db, ids_restantes)
    campos_cache = build_campos_cache_for_sub_base(db, sub_base=user.sub_base or "")

    active_route_ids = get_active_route_delivery_ids(db, user.motoboy_id)
    active_route_set = set(active_route_ids or [])

    finalizados: List[FinalizarLoteItemOut] = []
    bloqueados: List[FinalizarLoteBloqueadoOut] = []
    erros: List[FinalizarLoteErroOut] = []
    n_bloqueados_rota_ativa = 0
    coletas_para_recalcular: set[int] = set()
    ausencias_para_push: List[Tuple[int, str]] = []

    with defer_recalcular_coleta():
        for id_saida in ids_restantes:
            try:
                if id_saida in active_route_set:
                    s_preview = por_id.get(id_saida)
                    n_bloqueados_rota_ativa += 1
                    bloqueados.append(
                        FinalizarLoteBloqueadoOut(
                            id_saida=id_saida,
                            codigo=getattr(s_preview, "codigo", None) if s_preview else None,
                            motivo="Pedido faz parte da rota ativa. Finalize pela rota ou individualmente.",
                        )
                    )
                    continue

                s = por_id.get(id_saida)
                bloqueio = _validar_saida_para_finalizacao_lote(
                    s,
                    body.acao,
                    getattr(user, "motoboy_id", None),
                    user.sub_base,
                )
                if bloqueio:
                    bloqueados.append(
                        FinalizarLoteBloqueadoOut(
                            id_saida=id_saida,
                            codigo=getattr(s, "codigo", None) if s else None,
                            motivo=bloqueio,
                        )
                    )
                    continue

                assert s is not None
                detail = details_map.get(id_saida) or _get_detail_for_saida(db, id_saida)
                status_anterior = normalizar_status_saida(s.status) or (s.status or STATUS_EM_ROTA)

                nested = db.begin_nested()
                try:
                    if body.acao == "entregue":
                        faltantes = validate_campos_obrigatorios_conclusao(
                            db,
                            saida=s,
                            contexto="ENTREGUE",
                            detail=detail,
                            overrides=None,
                            campos_cache=campos_cache,
                            role=int(getattr(user, "role", 0) or 0),
                        )
                        if faltantes:
                            nested.rollback()
                            bloqueados.append(
                                FinalizarLoteBloqueadoOut(
                                    id_saida=id_saida,
                                    codigo=s.codigo,
                                    motivo=format_bloqueio_motivo(faltantes),
                                )
                            )
                            continue
                        _aplicar_entregue_lote(db, s, user, status_anterior)
                        status_novo = STATUS_ENTREGUE
                    else:
                        assert motivo is not None
                        overrides = (
                            {"observacao_ocorrencia": body.observacao}
                            if body.observacao is not None
                            else None
                        )
                        faltantes = validate_campos_obrigatorios_conclusao(
                            db,
                            saida=s,
                            contexto="AUSENTE",
                            detail=detail,
                            overrides=overrides,
                            campos_cache=campos_cache,
                            role=int(getattr(user, "role", 0) or 0),
                        )
                        if faltantes:
                            nested.rollback()
                            bloqueados.append(
                                FinalizarLoteBloqueadoOut(
                                    id_saida=id_saida,
                                    codigo=s.codigo,
                                    motivo=format_bloqueio_motivo(faltantes),
                                )
                            )
                            continue
                        _aplicar_ausente_lote(
                            db, s, user, motivo, body.observacao, detail, status_anterior
                        )
                        status_novo = STATUS_AUSENTE
                    nested.commit()
                except Exception:
                    nested.rollback()
                    raise

                id_coleta = getattr(s, "id_coleta", None)
                if id_coleta is not None:
                    try:
                        coletas_para_recalcular.add(int(id_coleta))
                    except (TypeError, ValueError):
                        pass
                if status_novo == STATUS_AUSENTE:
                    codigo = (getattr(s, "codigo", None) or "").strip() or str(id_saida)
                    ausencias_para_push.append((id_saida, codigo))
                finalizados.append(FinalizarLoteItemOut(id_saida=id_saida, status=status_novo))
            except Exception as exc:
                # Savepoint já isolou o item; não dar rollback da sessão inteira
                # (senão perde os finalizados anteriores do mesmo lote).
                logging.exception("finalizar_lote id_saida=%s", id_saida)
                erros.append(FinalizarLoteErroOut(id_saida=id_saida, mensagem=str(exc)))

        for id_coleta in sorted(coletas_para_recalcular):
            try:
                recalcular_coleta(db, id_coleta, commit=False)
            except Exception:
                logger.exception("finalizar_lote_recalcular_coleta id_coleta=%s", id_coleta)

        if finalizados or coletas_para_recalcular:
            db.commit()
            for item in finalizados:
                s_ref = por_id.get(item.id_saida)
                if s_ref is not None:
                    try:
                        db.refresh(s_ref)
                    except Exception:
                        pass

    if ausencias_para_push:
        try:
            from ausencia_bloqueio_service import esta_bloqueado_por_ausencias
            from push_notification_service import send_to_motoboy, send_to_staff_sub_base

            for id_saida, codigo in ausencias_para_push:
                try:
                    bloqueado, total = esta_bloqueado_por_ausencias(db, id_saida)
                    if not (bloqueado and total >= 3):
                        continue
                    mb_push = getattr(user, "motoboy_id", None)
                    if mb_push is not None:
                        send_to_motoboy(
                            db,
                            motoboy_id=int(mb_push),
                            sub_base=user.sub_base,
                            tipo="bloqueio_ausencia",
                            title="Pacote bloqueado",
                            body="Este pacote atingiu o limite de ausências. Só a base pode liberar nova tentativa.",
                            data={"id_saida": id_saida, "codigo": codigo},
                            chave_dedupe=str(id_saida),
                        )
                    send_to_staff_sub_base(
                        db,
                        sub_base=user.sub_base,
                        tipo="bloqueio_ausencia",
                        title="Pacote bloqueado por ausência",
                        body=f"Pacote {codigo} bloqueado por limite de ausências.",
                        data={"id_saida": id_saida, "codigo": codigo},
                        chave_dedupe=f"staff:{id_saida}",
                    )
                except Exception:
                    logger.exception("push_bloqueio_ausencia_lote_failed id_saida=%s", id_saida)
            db.commit()
        except Exception:
            logger.exception("push_bloqueio_ausencia_lote_outer_failed")

        try:
            from pedido_recusado_service import talvez_notificar_recusado_apos_ausencia

            motivo_desc = motivo.descricao if motivo is not None else None
            talvez_notificar_recusado_apos_ausencia(
                db,
                sub_base=user.sub_base,
                user=user,
                ids_e_motivos=[(sid, motivo_desc) for sid, _codigo in ausencias_para_push],
            )
        except Exception:
            logger.exception("push_pedido_recusado_lote_failed")

    rota_sync: Optional[RotaSyncOut] = None
    finalized_ids = {item.id_saida for item in finalizados}
    if finalized_ids & active_route_set:
        sync_raw = sync_active_route_after_delivery_update(
            db, user.motoboy_id, next(iter(finalized_ids & active_route_set))
        )
        if sync_raw.get("in_active_route") or sync_raw.get("rota_finalizada"):
            rota_sync = RotaSyncOut(**sync_raw)

    duration_ms = int((time.perf_counter() - t0) * 1000)
    audit_entrega(
        "finalizar_lote_done",
        user_id=user.id,
        motoboy_id=user.motoboy_id,
        duration_ms=duration_ms,
        n_ids=len(ids_unicos),
        n_finalizados=len(finalizados),
        n_bloqueados=len(bloqueados),
        n_bloqueados_rota_ativa=n_bloqueados_rota_ativa,
        n_erros=len(erros),
        n_obsoletos=len(obsoletos),
        acao=body.acao,
    )

    return FinalizarLoteResponse(
        finalizados=finalizados,
        bloqueados=bloqueados,
        erros=erros,
        obsoletos=obsoletos,
        rota_sync=rota_sync,
    )


# ============================================================
# POST /mobile/entrega/{id}/entregue
# ============================================================
@router.post("/entrega/{id_saida}/entregue")
def marcar_entregue(
    id_saida: int,
    body: Optional[EntregueBody] = Body(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
    x_client_action_id: Optional[str] = Header(None, alias="X-Client-Action-Id"),
):
    """Marca entrega como ENTREGUE. Permite SAIU_PARA_ENTREGA ou EM_ROTA (roteirização opcional).
    Se body for enviado, preenche tipo_recebedor, nome_recebedor, tipo_documento, numero_documento, observacao_entrega em saidas_detail."""
    client_action_id = norm_client_action_id(x_client_action_id)
    exigir_confirmacao_saidas(db, sub_base=user.sub_base, saida_ids=[id_saida])
    s = _get_saida_for_actor(db, id_saida, user)
    status_norm = normalizar_status_saida(s.status)
    credito_entregador = _id_entregador_credito(user)
    audit_entrega(
        "marcar_entregue_attempt",
        id_saida=id_saida,
        user_id=user.id,
        motoboy_id=getattr(user, "motoboy_id", None),
        client_action_id=client_action_id,
        status_atual=status_norm,
        has_body=bool(body),
    )

    def _set_if_present(detail: SaidaDetail) -> None:
        if not body:
            return
        if body.tipo_recebedor is not None:
            detail.tipo_recebedor = (body.tipo_recebedor or "").strip() or None
        if body.nome_recebedor is not None:
            detail.nome_recebedor = (body.nome_recebedor or "").strip() or None
        if body.tipo_documento is not None:
            detail.tipo_documento = (body.tipo_documento or "").strip() or None
        if body.numero_documento is not None:
            detail.numero_documento = (body.numero_documento or "").strip() or None
        if body.observacao_entrega is not None:
            detail.observacao_entrega = (body.observacao_entrega or "").strip() or None

    def _upsert_detail_com_body() -> None:
        if not body:
            return
        detail = _get_detail_for_saida(db, id_saida)
        if detail:
            _set_if_present(detail)
            detail.id_entregador = credito_entregador
        else:
            detail = SaidaDetail(
                id_saida=id_saida,
                id_entregador=credito_entregador,
                status=s.status or STATUS_EM_ROTA,
                tentativa=1,
            )
            _set_if_present(detail)
            db.add(detail)

    if _status_esta_finalizado(status_norm):
        if status_norm == STATUS_ENTREGUE and body:
            _upsert_detail_com_body()
            db.commit()
            db.refresh(s)
            audit_entrega(
                "marcar_entregue_result",
                result="complemento",
                id_saida=id_saida,
                user_id=user.id,
                motoboy_id=user.motoboy_id,
                client_action_id=client_action_id,
                status_atual=status_norm,
            )
            return _marcacao_response(db, s, complemento=True)
        audit_entrega(
            "marcar_entregue_result",
            result="reject",
            code="STATUS_FINALIZADO",
            id_saida=id_saida,
            user_id=user.id,
            motoboy_id=user.motoboy_id,
            client_action_id=client_action_id,
            status_atual=status_norm,
        )
        raise HTTPException(status_code=422, detail=_status_finalizado_detail(s, status_norm))
    if status_norm == STATUS_AUSENTE:
        audit_entrega(
            "marcar_entregue_result",
            result="reject",
            code="REQUER_NOVA_TENTATIVA",
            id_saida=id_saida,
            user_id=user.id,
            motoboy_id=user.motoboy_id,
            client_action_id=client_action_id,
            status_atual=status_norm,
        )
        raise HTTPException(
            status_code=422,
            detail={
                "code": "REQUER_NOVA_TENTATIVA",
                "message": "Registre uma nova tentativa antes de marcar como entregue.",
            },
        )
    # "saiu" legado (Registros/web) é elegível; AGUARDANDO_CONFIRMACAO_SAIDA permanece bloqueado.
    if status_norm not in (STATUS_SAIU_PARA_ENTREGA, STATUS_EM_ROTA, "saiu"):
        audit_entrega(
            "marcar_entregue_result",
            result="reject",
            code="STATUS_INVALIDO",
            id_saida=id_saida,
            user_id=user.id,
            motoboy_id=user.motoboy_id,
            client_action_id=client_action_id,
            status_atual=status_norm,
        )
        raise HTTPException(
            status_code=422,
            detail="Status atual não permite marcar como entregue.",
        )

    _upsert_detail_com_body()

    detail_atual = _get_detail_for_saida(db, id_saida)
    overrides = {}
    if body:
        if body.tipo_recebedor is not None:
            overrides["tipo_recebedor"] = body.tipo_recebedor
        if body.nome_recebedor is not None:
            overrides["nome_recebedor"] = body.nome_recebedor
        if body.numero_documento is not None:
            overrides["numero_documento"] = body.numero_documento
        if body.observacao_entrega is not None:
            overrides["observacao_entrega"] = body.observacao_entrega
    faltantes = validate_campos_obrigatorios_conclusao(
        db,
        saida=s,
        contexto="ENTREGUE",
        detail=detail_atual,
        overrides=overrides,
        role=int(getattr(user, "role", 0) or 0),
    )
    try:
        raise_if_campos_obrigatorios_faltando(faltantes)
    except HTTPException:
        audit_entrega(
            "marcar_entregue_result",
            result="reject",
            code="CAMPOS_OBRIGATORIOS_FALTANDO",
            id_saida=id_saida,
            user_id=user.id,
            motoboy_id=user.motoboy_id,
            client_action_id=client_action_id,
            status_atual=status_norm,
            faltantes=faltantes,
        )
        raise

    status_anterior = status_norm
    s.status = STATUS_ENTREGUE
    s.data_hora_entrega = datetime.utcnow()  # deprecated: mantido em transição; ver saida_historico evento "entregue"
    db.add(
        SaidaHistorico(
            id_saida=id_saida,
            evento="entregue",
            status_anterior=status_anterior,
            status_novo=STATUS_ENTREGUE,
            user_id=user.id,
        )
    )
    from saida_transferencia_service import obsolecer_pendencias_da_saida

    obsolecer_pendencias_da_saida(db, id_saida=id_saida, user_id=user.id)
    db.commit()
    db.refresh(s)
    audit_entrega(
        "marcar_entregue_result",
        result="ok",
        id_saida=id_saida,
        user_id=user.id,
        motoboy_id=user.motoboy_id,
        client_action_id=client_action_id,
        status_anterior=status_anterior,
        status_novo=STATUS_ENTREGUE,
    )
    return _marcacao_response(db, s, motoboy_id=user.motoboy_id)


# ============================================================
# POST /mobile/entrega/{id}/ausente
# ============================================================
@router.post("/entrega/{id_saida}/ausente")
def marcar_ausente(
    id_saida: int,
    body: AusenteBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
    x_client_action_id: Optional[str] = Header(None, alias="X-Client-Action-Id"),
):
    """Marca entrega como AUSENTE com motivo. Permite SAIU_PARA_ENTREGA ou EM_ROTA."""
    client_action_id = norm_client_action_id(x_client_action_id)
    exigir_confirmacao_saidas(db, sub_base=user.sub_base, saida_ids=[id_saida])
    s = _get_saida_for_actor(db, id_saida, user)
    status_norm = normalizar_status_saida(s.status)
    audit_entrega(
        "marcar_ausente_attempt",
        id_saida=id_saida,
        user_id=user.id,
        motoboy_id=user.motoboy_id,
        client_action_id=client_action_id,
        status_atual=status_norm,
        motivo_id=body.motivo_id,
    )
    # Já ausente: idempotente para a outbox (mesmo código que ENTREGUE/CANCELADO).
    if status_norm == STATUS_AUSENTE:
        audit_entrega(
            "marcar_ausente_result",
            result="reject",
            code="STATUS_FINALIZADO",
            id_saida=id_saida,
            user_id=user.id,
            client_action_id=client_action_id,
            status_atual=status_norm,
        )
        raise HTTPException(status_code=422, detail=_status_finalizado_detail(s, status_norm))
    if _status_esta_finalizado(status_norm):
        audit_entrega(
            "marcar_ausente_result",
            result="reject",
            code="STATUS_FINALIZADO",
            id_saida=id_saida,
            user_id=user.id,
            client_action_id=client_action_id,
            status_atual=status_norm,
        )
        raise HTTPException(status_code=422, detail=_status_finalizado_detail(s, status_norm))
    # "saiu" legado (Registros/web) é elegível; AGUARDANDO_CONFIRMACAO_SAIDA permanece bloqueado.
    if status_norm not in (STATUS_SAIU_PARA_ENTREGA, STATUS_EM_ROTA, "saiu"):
        audit_entrega(
            "marcar_ausente_result",
            result="reject",
            code="STATUS_INVALIDO",
            id_saida=id_saida,
            user_id=user.id,
            client_action_id=client_action_id,
            status_atual=status_norm,
        )
        raise HTTPException(
            status_code=422,
            detail="Status atual não permite marcar como ausente.",
        )
    motivo = db.get(MotivoAusencia, body.motivo_id)
    if not motivo or not motivo.ativo:
        raise HTTPException(status_code=422, detail="Motivo de ausência inválido.")
    if motivo.descricao.strip().lower() == "outro" and not (body.observacao or "").strip():
        raise HTTPException(status_code=422, detail="Observação obrigatória quando motivo é 'Outro'.")

    detail_atual = _get_detail_for_saida(db, id_saida)
    faltantes = validate_campos_obrigatorios_conclusao(
        db,
        saida=s,
        contexto="AUSENTE",
        detail=detail_atual,
        overrides={"observacao_ocorrencia": body.observacao} if body.observacao is not None else None,
        role=int(getattr(user, "role", 0) or 0),
    )
    try:
        raise_if_campos_obrigatorios_faltando(faltantes)
    except HTTPException:
        audit_entrega(
            "marcar_ausente_result",
            result="reject",
            code="CAMPOS_OBRIGATORIOS_FALTANDO",
            id_saida=id_saida,
            user_id=user.id,
            client_action_id=client_action_id,
            faltantes=faltantes,
        )
        raise

    status_anterior = status_norm
    s.status = STATUS_AUSENTE
    detail = _get_detail_for_saida(db, id_saida)
    obs = (body.observacao or "").strip() or None
    tentativa_atual = int(getattr(detail, "tentativa", None) or 1) if detail else 1
    if detail:
        detail.motivo_ocorrencia = motivo.descricao
        detail.observacao_ocorrencia = obs
        detail.id_entregador = _id_entregador_credito(user)
    else:
        detail = SaidaDetail(
            id_saida=id_saida,
            id_entregador=_id_entregador_credito(user),
            status=STATUS_AUSENTE,
            motivo_ocorrencia=motivo.descricao,
            observacao_ocorrencia=obs,
        )
        db.add(detail)
    db.add(
        SaidaHistorico(
            id_saida=id_saida,
            evento="ausente",
            status_anterior=status_anterior,
            status_novo=STATUS_AUSENTE,
            user_id=user.id,
            payload=build_ausencia_historico_payload(
                motivo=motivo.descricao,
                observacao=obs,
                tentativa=tentativa_atual,
            ),
        )
    )
    from saida_transferencia_service import obsolecer_pendencias_da_saida

    obsolecer_pendencias_da_saida(db, id_saida=id_saida, user_id=user.id)
    db.commit()
    db.refresh(s)
    try:
        from ausencia_bloqueio_service import esta_bloqueado_por_ausencias
        from push_notification_service import send_to_motoboy, send_to_staff_sub_base

        bloqueado, total = esta_bloqueado_por_ausencias(db, id_saida)
        if bloqueado and total >= 3:
            codigo = (getattr(s, "codigo", None) or "").strip() or str(id_saida)
            mb_push = getattr(user, "motoboy_id", None)
            if mb_push is not None:
                send_to_motoboy(
                    db,
                    motoboy_id=int(mb_push),
                    sub_base=user.sub_base,
                    tipo="bloqueio_ausencia",
                    title="Pacote bloqueado",
                    body="Este pacote atingiu o limite de ausências. Só a base pode liberar nova tentativa.",
                    data={"id_saida": id_saida, "codigo": codigo},
                    chave_dedupe=str(id_saida),
                )
            send_to_staff_sub_base(
                db,
                sub_base=user.sub_base,
                tipo="bloqueio_ausencia",
                title="Pacote bloqueado por ausência",
                body=f"Pacote {codigo} bloqueado por limite de ausências.",
                data={"id_saida": id_saida, "codigo": codigo},
                chave_dedupe=f"staff:{id_saida}",
            )
            db.commit()
    except Exception:
        logger.exception("push_bloqueio_ausencia_failed id_saida=%s", id_saida)
    try:
        from pedido_recusado_service import talvez_notificar_recusado_apos_ausencia

        talvez_notificar_recusado_apos_ausencia(
            db,
            sub_base=user.sub_base,
            user=user,
            ids_e_motivos=[(id_saida, motivo.descricao)],
        )
    except Exception:
        logger.exception("push_pedido_recusado_failed id_saida=%s", id_saida)
    audit_entrega(
        "marcar_ausente_result",
        result="ok",
        id_saida=id_saida,
        user_id=user.id,
        motoboy_id=user.motoboy_id,
        client_action_id=client_action_id,
        status_anterior=status_anterior,
        status_novo=STATUS_AUSENTE,
    )
    return _marcacao_response(db, s, motoboy_id=user.motoboy_id)


# ============================================================
# Devolução sub_base → base coletada
# ============================================================
class DevolverBody(BaseModel):
    # Campo do body; no histórico vira observacao_ocorrencia.
    observacao: Optional[str] = Field(default=None, max_length=500)
    recebido_por: Optional[str] = Field(default=None, max_length=120)
    base_coletada: Optional[str] = Field(default=None, max_length=120)


class DevolucaoBuscaOut(BaseModel):
    id_saida: int
    codigo: Optional[str] = None
    codigo_exibicao: Optional[str] = None
    status: str
    status_label: str
    servico: Optional[str] = None
    base: Optional[str] = None
    cliente: Optional[str] = None
    endereco: Optional[str] = None
    endereco_formatado: Optional[str] = None
    ja_cancelado: bool = False


def _require_devolucao_habilitada(db: Session, sub_base: Optional[str]) -> Owner:
    if not sub_base:
        raise HTTPException(status_code=401, detail="Usuário inválido.")
    owner = db.scalar(select(Owner).where(Owner.sub_base == sub_base))
    if not owner or not bool(getattr(owner, "devolucao_sub_base_habilitada", False)):
        raise HTTPException(
            status_code=403,
            detail="Devolução pelo app não está habilitada para esta base.",
        )
    return owner


def _require_devolucao_autorizada(db: Session, user: User) -> Owner:
    """Config ligada + staff (0–3) ou motoboy com pode_realizar_coleta."""
    from devolucao_permissao import assert_user_pode_devolver

    owner = _require_devolucao_habilitada(db, user.sub_base)
    assert_user_pode_devolver(
        user,
        config_ligada=bool(getattr(owner, "devolucao_sub_base_habilitada", False)),
    )
    return owner


def _get_saida_for_devolucao(db: Session, id_saida: int, sub_base: str) -> Saida:
    obj = db.get(Saida, id_saida)
    if not obj or obj.sub_base != sub_base:
        raise HTTPException(status_code=404, detail="Pacote não encontrado nesta base.")
    return obj


def _resolver_base_coletada_devolucao(
    db: Session,
    *,
    saida: Saida,
    sub_base: str,
    base_coletada_body: Optional[str],
) -> str:
    base_pacote = (saida.base or "").strip()
    if base_pacote:
        return base_pacote
    escolhida = (base_coletada_body or "").strip()
    if not escolhida:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "BASE_COLETADA_OBRIGATORIA",
                "message": "Selecione a base cadastrada que recebeu a devolução.",
            },
        )
    row = db.scalar(
        select(BasePreco).where(
            BasePreco.sub_base == sub_base,
            BasePreco.ativo.is_(True),
            func.upper(func.trim(BasePreco.base)) == escolhida.upper(),
        )
    )
    if row is None:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "BASE_COLETADA_INVALIDA",
                "message": "Base selecionada não está ativa nesta operação.",
            },
        )
    return (row.base or escolhida).strip()


def _tem_evento_devolucao(db: Session, id_saida: int) -> bool:
    return (
        db.scalar(
            select(SaidaHistorico.id).where(
                SaidaHistorico.id_saida == id_saida,
                SaidaHistorico.evento == "devolucao",
            ).limit(1)
        )
        is not None
    )


def _ultimo_historico_ts(db: Session, id_saida: int):
    return db.scalar(
        select(func.max(SaidaHistorico.timestamp)).where(SaidaHistorico.id_saida == id_saida)
    )


def _tem_foto_devolucao_atual(detail: Optional[SaidaDetail], *, after_ts=None) -> bool:
    items = parse_foto_items(detail.foto_url if detail else None)
    return tem_foto_evento_apos(items, evento="devolucao", after_ts=after_ts)


@router.get("/devolucao/buscar", response_model=DevolucaoBuscaOut)
def buscar_pacote_devolucao(
    codigo: str = Query(..., min_length=1),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_mobile_scan_user),
):
    """Localiza qualquer pacote da sub_base para devolução (config + permissão)."""
    sub_base = user.sub_base
    _require_devolucao_autorizada(db, user)
    from saidas_routes import _buscar_saida_codigo_exato, _normalizar_codigo_busca_listar
    from saida_operacional_pure import rotulo_situacao

    codigo_norm = _normalizar_codigo_busca_listar(codigo)
    if not codigo_norm:
        raise HTTPException(status_code=422, detail="Informe um código válido.")
    s = _buscar_saida_codigo_exato(db, sub_base, codigo_norm)
    if s is None:
        raise HTTPException(status_code=404, detail="Pacote não encontrado nesta base.")
    detail = _get_detail_for_saida(db, s.id_saida)
    status_norm = normalizar_status_saida(s.status)
    endereco = None
    if detail and (detail.dest_rua or detail.dest_numero):
        parts = [p for p in [detail.dest_rua, detail.dest_numero, detail.dest_complemento] if p]
        endereco = ", ".join(parts) if parts else None
    return DevolucaoBuscaOut(
        id_saida=int(s.id_saida),
        codigo=s.codigo,
        codigo_exibicao=None,
        status=status_norm,
        status_label=rotulo_situacao(status_norm),
        servico=s.servico,
        base=(s.base or "").strip() or None,
        cliente=(detail.dest_nome or "").strip() or None if detail else None,
        endereco=endereco,
        endereco_formatado=(detail.endereco_formatado or "").strip() or None if detail else None,
        ja_cancelado=status_norm == STATUS_CANCELADO,
    )


@router.post("/entrega/{id_saida}/devolver")
def marcar_devolver(
    id_saida: int,
    body: DevolverBody = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_mobile_scan_user),
    x_client_action_id: Optional[str] = Header(None, alias="X-Client-Action-Id"),
):
    """Devolve pacote da sub_base à base coletada. Qualquer status; cancela se ainda não estiver cancelado."""
    client_action_id = norm_client_action_id(x_client_action_id)
    audit_entrega(
        "marcar_devolver_attempt",
        id_saida=id_saida,
        user_id=user.id,
        motoboy_id=getattr(user, "motoboy_id", None),
        client_action_id=client_action_id,
    )

    sub_base = user.sub_base
    _require_devolucao_autorizada(db, user)
    s = _get_saida_for_devolucao(db, id_saida, sub_base)
    status_norm = normalizar_status_saida(s.status)
    ja_cancelado = status_norm == STATUS_CANCELADO

    # Retry da outbox / segundo POST: já há ação devolucao → idempotente.
    if _tem_evento_devolucao(db, id_saida):
        audit_entrega(
            "marcar_devolver_result",
            result="reject",
            code="STATUS_FINALIZADO",
            id_saida=id_saida,
            user_id=user.id,
            client_action_id=client_action_id,
            status_atual=status_norm,
        )
        raise HTTPException(status_code=422, detail=_status_finalizado_detail(s, status_norm))

    recebido_por = (body.recebido_por or "").strip()
    if not recebido_por:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "RECEBIDO_POR_OBRIGATORIO",
                "message": "Informe o nome de quem recebeu a devolução.",
            },
        )

    base_destino = _resolver_base_coletada_devolucao(
        db,
        saida=s,
        sub_base=sub_base,
        base_coletada_body=body.base_coletada,
    )

    detail = _get_detail_for_saida(db, id_saida)
    after_ts = _ultimo_historico_ts(db, id_saida)
    if not _tem_foto_devolucao_atual(detail, after_ts=after_ts):
        audit_entrega(
            "marcar_devolver_result",
            result="reject",
            code="FOTO_OBRIGATORIA",
            id_saida=id_saida,
            user_id=user.id,
            client_action_id=client_action_id,
        )
        raise HTTPException(
            status_code=422,
            detail={
                "code": "FOTO_OBRIGATORIA",
                "message": "Tire a foto do comprovante de devolução antes de confirmar.",
            },
        )

    status_anterior = status_norm
    status_novo = STATUS_CANCELADO
    if not ja_cancelado:
        motoboy_anterior = s.motoboy_id
        s.status = STATUS_CANCELADO
        itens = db.scalars(
            select(OwnerCobrancaItem).where(OwnerCobrancaItem.id_saida == id_saida)
        ).all()
        for item in itens:
            item.cancelado = True
        from saida_transferencia_service import obsolecer_pendencias_da_saida

        obsolecer_pendencias_da_saida(
            db, id_saida=id_saida, user_id=getattr(user, "id", None)
        )
        encerrar_item_da_operacao_anterior(
            db,
            sub_base=sub_base,
            motoboy_id=motoboy_anterior,
            id_saida=id_saida,
            motivo="CANCELADO",
            user_id=getattr(user, "id", None),
        )

    obs = (body.observacao or "").strip() or None
    payload_data: Dict[str, Any] = {
        "base_coletada": base_destino,
        "recebido_por": recebido_por,
    }
    if obs:
        payload_data["observacao_ocorrencia"] = obs

    db.add(
        SaidaHistorico(
            id_saida=id_saida,
            evento="devolucao",
            status_anterior=status_anterior,
            status_novo=status_novo,
            user_id=user.id,
            payload=json.dumps(payload_data, ensure_ascii=False),
        )
    )
    db.commit()
    db.refresh(s)
    audit_entrega(
        "marcar_devolver_result",
        result="ok",
        id_saida=id_saida,
        user_id=user.id,
        motoboy_id=getattr(user, "motoboy_id", None),
        client_action_id=client_action_id,
        status_anterior=status_anterior,
        status_novo=status_novo,
        ja_cancelado=ja_cancelado,
    )
    return _marcacao_response(db, s, motoboy_id=getattr(user, "motoboy_id", None))


# ============================================================
# POST /mobile/entrega/{id}/nova-tentativa
# ============================================================
@router.post("/entrega/{id_saida}/nova-tentativa")
def nova_tentativa(
    id_saida: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """Coloca pedido AUSENTE de volta em SAIU_PARA_ENTREGA e incrementa tentativa."""
    s = _get_saida_for_motoboy(db, id_saida, user.motoboy_id, user.sub_base)
    status_norm = normalizar_status_saida(s.status)
    if status_norm != STATUS_AUSENTE:
        raise HTTPException(status_code=422, detail="Só é possível nova tentativa para entregas ausentes.")
    raise_if_bloqueado_ausencias(db, id_saida)
    s.status = STATUS_SAIU_PARA_ENTREGA
    detail = _get_detail_for_saida(db, id_saida)
    if detail:
        detail.tentativa = (detail.tentativa or 1) + 1
    else:
        detail = SaidaDetail(
            id_saida=id_saida,
            id_entregador=user.motoboy_id,
            status=STATUS_SAIU_PARA_ENTREGA,
            tentativa=2,
        )
        db.add(detail)
    db.add(
        SaidaHistorico(
            id_saida=id_saida,
            evento="nova_tentativa",
            status_anterior=STATUS_AUSENTE,
            status_novo=STATUS_SAIU_PARA_ENTREGA,
            user_id=user.id,
        )
    )
    db.commit()
    return {"ok": True, "id_saida": id_saida, "tentativa": detail.tentativa}


# ============================================================
# GET /mobile/motivos-ausencia
# ============================================================
@router.get("/motivos-ausencia", response_model=List[MotivoAusenciaOut])
def listar_motivos_ausencia(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """Lista motivos de ausência ativos para o combo."""
    rows = db.scalars(
        select(MotivoAusencia).where(MotivoAusencia.ativo.is_(True)).order_by(MotivoAusencia.id)
    ).all()
    return [MotivoAusenciaOut(id=r.id, descricao=r.descricao) for r in rows]


class PedidoRecusadoItemOut(BaseModel):
    id_saida: int
    codigo: Optional[str] = None
    codigo_exibicao: Optional[str] = None
    servico: Optional[str] = None


class PedidosRecusadosOut(BaseModel):
    total: int
    items: List[PedidoRecusadoItemOut]


# ============================================================
# GET /mobile/pedidos-recusados — fila admin (ausente + motivo Recusado)
# ============================================================
@router.get("/pedidos-recusados", response_model=PedidosRecusadosOut)
def listar_pedidos_recusados_admin(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Lista ausentes atuais com motivo Recusado da sub_base (root/admin)."""
    from pedido_recusado_service import listar_pedidos_recusados, require_admin_root_sub_base

    sub_base = require_admin_root_sub_base(user)
    rows = listar_pedidos_recusados(db, sub_base=sub_base)
    items = [
        PedidoRecusadoItemOut(
            id_saida=int(r["id_saida"]),
            codigo=r.get("codigo"),
            codigo_exibicao=r.get("codigo_exibicao"),
            servico=r.get("servico"),
        )
        for r in rows
    ]
    return PedidosRecusadosOut(total=len(items), items=items)


# ============================================================
# POST /mobile/scan — leituras sequenciais (igual web): INSERT novo ou atribui existente
# ============================================================
def _nome_motoboy_atual(db: Session, saida: Saida) -> str:
    if not saida or not saida.motoboy_id:
        return ""
    motoboy = db.get(Motoboy, saida.motoboy_id)
    if not motoboy:
        return ""
    nome = (_get_motoboy_nome(db, motoboy) or "").strip()
    return nome


def _motoboy_id_para_scan_actor(db: Session, user: User) -> Optional[int]:
    """
    Titular da leitura no scan:
    - role 4: motoboy da sessão
    - staff 0–2: Motoboy operacional (obrigatório)
    """
    role = int(getattr(user, "role", 0) or 0)
    if role == 4:
        mid = getattr(user, "motoboy_id", None)
        return int(mid) if mid else None
    if _is_staff_entrega_role(role):
        from motoboy_operacional_service import attach_motoboy_operacional_to_user

        return attach_motoboy_operacional_to_user(db, user)
    return None


def _scan_conflito_outro_titular(
    *,
    nome_atual: str,
    id_saida: int,
    status_atual: Optional[str] = None,
    staff: bool,
) -> JSONResponse:
    content: Dict[str, Any] = {
        "conflito": True,
        "motoboy_atual": nome_atual,
        "id_saida": id_saida,
    }
    if status_atual is not None:
        content["status_atual"] = status_atual
    if staff:
        content["staff_assume_imediato"] = True
    return JSONResponse(status_code=409, content=content)


def _owner_valor_por_sub_base(db: Session, user: User, sub_base: str) -> Decimal:
    raw = getattr(user, "owner_valor", Decimal("0")) or Decimal("0")
    try:
        valor = Decimal(str(raw))
    except Exception:
        valor = Decimal("0")
    if valor > 0:
        return valor
    # Cache por request via atributo efêmero no user (evita N SELECTs no mesmo request)
    cache_key = "_owner_valor_cache"
    cached = getattr(user, cache_key, None)
    if isinstance(cached, dict) and sub_base in cached:
        return cached[sub_base]
    owner = db.scalar(select(Owner).where(Owner.sub_base == sub_base))
    resolved = Decimal(getattr(owner, "valor", 0) or 0) if owner else Decimal("0")
    bucket = cached if isinstance(cached, dict) else {}
    bucket[sub_base] = resolved
    try:
        setattr(user, cache_key, bucket)
    except Exception:
        pass
    return resolved


def _garantir_cobranca_owner_saida(db: Session, saida: Saida, owner_valor: Decimal) -> None:
    ja_cobrado = db.scalar(
        select(exists().where(
            OwnerCobrancaItem.id_saida == saida.id_saida,
            OwnerCobrancaItem.cancelado.is_(False),
        ))
    )
    if ja_cobrado:
        return
    db.add(
        OwnerCobrancaItem(
            sub_base=saida.sub_base or "",
            id_coleta=None,
            id_saida=saida.id_saida,
            valor=owner_valor,
        )
    )


def _scan_origem(raw: Optional[str]) -> str:
    origem = (raw or "camera").strip().lower()
    if origem not in ("camera", "manual"):
        return "camera"
    return origem


def _lock_saida_para_scan(db: Session, id_saida: int, sub_base: str) -> Saida:
    """Trava a linha só no momento da escrita — evita segurar FOR UPDATE em conflitos/leituras."""
    saida = db.scalar(
        select(Saida).where(
            Saida.id_saida == id_saida,
            Saida.sub_base == sub_base,
        ).with_for_update()
    )
    if not saida:
        raise HTTPException(status_code=404, detail="Saída não encontrada.")
    return saida


@router.post("/scan")
def scan_codigo(
    body: ScanBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_mobile_scan_user),
):
    """
    Leituras sequenciais (igual web): se código não existe -> INSERT novo e atribui ao motoboy.
    Se existe: valida status (não permite cancelado, entregue, em_rota de outro).
    Retorna status na resposta de erro quando bloqueia por status.
    """
    raw = body.codigo.strip()
    sub_base = user.sub_base
    role = int(getattr(user, "role", 0) or 0)
    # Staff: exige Motoboy operacional. Motoboy: id da sessão.
    motoboy_id = _motoboy_id_para_scan_actor(db, user)
    status_scan = STATUS_SAIU_PARA_ENTREGA if motoboy_id else "saiu"
    if not sub_base:
        raise HTTPException(status_code=403, detail="Sub-base não definida.")
    owner_valor = _owner_valor_por_sub_base(db, user, sub_base)
    campos_cache = build_campos_cache_for_sub_base(db, sub_base=sub_base)

    origem = ensure_manual_code_entry_allowed(db, user, origem=getattr(body, "origem", None))
    strict_qr = origem == "camera"
    if strict_qr and not is_qr_like_scan_payload(raw):
        raise HTTPException(
            status_code=422,
            detail="Leitura inválida pela câmera. Use apenas QRCode da etiqueta.",
        )

    codigo, servico, qr_payload_raw = normalize_codigo(raw, strict_qr=strict_qr)
    if codigo is None:
        raise HTTPException(
            status_code=422,
            detail=(
                "QRCode inválido. Leia novamente o QR da etiqueta."
                if strict_qr
                else "Código inválido. Verifique o formato do QR/código de barras."
            ),
        )

    # Leitura sem lock: conflitos/bloqueios não devem segurar conexão do pool.
    saida = db.scalar(
        select(Saida).where(
            Saida.codigo == codigo,
            Saida.sub_base == sub_base,
        )
    )
    from hub_ownership import checar_propriedade_bipagem

    bloqueio_hub = checar_propriedade_bipagem(
        db,
        sub_base=sub_base,
        codigo=codigo,
        qr_payload_raw=qr_payload_raw,
        saida_local=saida,
    )
    if bloqueio_hub is not None:
        return bloqueio_hub
    from hub_copia import STATUS_RECEBIDO_TRANSPORTADORA, garantir_copia_leitura

    saida = garantir_copia_leitura(
        db,
        sub_base=sub_base,
        codigo=codigo,
        saida_local=saida,
        status_inicial=STATUS_RECEBIDO_TRANSPORTADORA,
        username=getattr(user, "username", None),
        user_id=getattr(user, "id", None),
        qr_payload_raw=qr_payload_raw,
    )

    # Resolve flags do Owner 1x (JWT pode estar desatualizado).
    cache_key = "_politicas_saida_resolved"
    cached = getattr(user, cache_key, None)
    exigir_coleta_antes_da_entrada = False
    if isinstance(cached, tuple) and len(cached) == 4:
        ignorar_coleta, entrada_obrigatoria, fluxo_sessao, exigir_coleta_antes_da_entrada = cached
    else:
        ignorar_coleta = bool(getattr(user, "ignorar_coleta", False))
        entrada_obrigatoria = bool(getattr(user, "entrada_obrigatoria_habilitada", False))
        fluxo_sessao = False
        owner_flag = db.scalar(select(Owner).where(Owner.sub_base == sub_base))
        if owner_flag is not None:
            ignorar_coleta = bool(owner_flag.ignorar_coleta)
            entrada_obrigatoria = bool(
                getattr(owner_flag, "entrada_obrigatoria_habilitada", False)
            )
            fluxo_sessao = bool(
                getattr(owner_flag, "confirmacao_saida_sessoes_habilitada", False)
            )
            exigir_coleta_antes_da_entrada = bool(
                getattr(owner_flag, "exigir_coleta_antes_da_entrada", False)
            )
        try:
            setattr(
                user,
                cache_key,
                (
                    ignorar_coleta,
                    entrada_obrigatoria,
                    fluxo_sessao,
                    exigir_coleta_antes_da_entrada,
                ),
            )
        except Exception:
            pass
    coleta_habilitada = not ignorar_coleta
    entrada_habilitada = entrada_obrigatoria
    if motoboy_id is not None and fluxo_sessao:
        status_scan = STATUS_AGUARDANDO_CONFIRMACAO

    # ——— Código não existe: registrar como novo (leitura sequencial, igual web) ———
    if not saida:
        raise_if_selecao_sem_registro(origem)
        gate = avaliar_prerequisito_saida(
            coleta_habilitada=coleta_habilitada,
            entrada_habilitada=entrada_habilitada,
            saida_existe=False,
            exigir_coleta_antes_da_entrada=exigir_coleta_antes_da_entrada,
        )
        if gate:
            return JSONResponse(status_code=422, content=gate)
        motoboy = db.get(Motoboy, motoboy_id) if motoboy_id else None
        entregador_nome = _get_motoboy_nome(db, motoboy) if motoboy else (user.username or "Operacao Mobile")
        servico_val = canonicalize_servico(servico)
        if servico_val == "Avulso":
            ensure_lancar_avulso_allowed(db, user, contexto="saida")
        qr_raw = qr_payload_raw.strip() if (qr_payload_raw and should_store_qr_payload_raw(servico_val, qr_payload_raw)) else None
        try:
            nova = Saida(
                sub_base=sub_base,
                username=user.username,
                entregador=entregador_nome,
                entregador_id=None,
                motoboy_id=motoboy_id,
                codigo=codigo,
                servico=servico_val,
                status=status_scan,
                qr_payload_raw=qr_raw or None,
            )
            db.add(nova)
            db.flush()
            qr_result = apply_qr_payload_if_needed(nova, None, servico_val)
            _garantir_cobranca_owner_saida(db, nova, owner_valor)
            db.add(
                SaidaHistorico(
                    id_saida=nova.id_saida,
                    evento="leitura_saida" if fluxo_sessao else "scan",
                    status_novo=status_scan,
                    user_id=user.id,
                )
            )
            sessao = None
            if motoboy_id is not None and fluxo_sessao:
                sessao = incluir_saida_na_sessao(
                    db,
                    saida=nova,
                    sub_base=sub_base,
                    motoboy_id=int(motoboy_id),
                    user_id=getattr(user, "id", None),
                    flag_ja_validada=True,
                )
            db.commit()
            # flush já preencheu id_saida; evita refresh + SELECTs de campos.
            return _scan_response_com_qr(
                {
                    "ok": True,
                    "conflito": False,
                    "ja_existia": False,
                    "entrega": _scan_item_leve(nova, campos_cache=campos_cache),
                    **_scan_session_payload(sessao, ativo=fluxo_sessao, db=db),
                },
                qr_result,
            )
        except Exception as e:
            db.rollback()
            raise HTTPException(status_code=500, detail=f"Erro ao registrar leitura: {e}")

    # ——— Existe: validar status (não permitir cancelado, entregue, em_rota de outro) ———
    status_norm = normalizar_status_saida(saida.status)

    if status_norm == STATUS_ENTREGUE:
        mesmo_ent = motoboy_id is not None and saida.motoboy_id == motoboy_id
        if not mesmo_ent and motoboy_id is not None:
            nome_atual = _nome_motoboy_atual(db, saida) or saida.entregador or "outro motoboy"
            registrar_log_leitura_critico(
                sub_base=sub_base,
                username=getattr(user, "username", None),
                origem=origem,
                tipo="saida",
                codigo=saida.codigo,
                resultado="atribuido_a_outro",
                role=role,
                motoboy_id=motoboy_id,
                id_saida=saida.id_saida,
                origem_app="mobile",
                endpoint="/mobile/scan",
                db=db,
            )
            return JSONResponse(
                status_code=409,
                content={
                    "conflito": True,
                    "motoboy_atual": nome_atual,
                    "id_saida": saida.id_saida,
                    "status_atual": status_norm,
                },
            )
        registrar_log_leitura_critico(
            sub_base=sub_base,
            username=getattr(user, "username", None),
            origem=origem,
            tipo="saida",
            codigo=saida.codigo,
            resultado="bloqueio_status_finalizado",
            role=role,
            motoboy_id=motoboy_id,
            id_saida=saida.id_saida,
            origem_app="mobile",
            endpoint="/mobile/scan",
            db=db,
        )
        return JSONResponse(
            status_code=422,
            content=_status_finalizado_detail(saida, status_norm),
        )

    if status_norm == STATUS_CANCELADO:
        registrar_log_leitura_critico(
            sub_base=sub_base,
            username=getattr(user, "username", None),
            origem=origem,
            tipo="saida",
            codigo=saida.codigo,
            resultado="bloqueio_status_finalizado",
            role=role,
            motoboy_id=motoboy_id,
            id_saida=saida.id_saida,
            origem_app="mobile",
            endpoint="/mobile/scan",
            db=db,
        )
        return JSONResponse(
            status_code=422,
            content=_status_finalizado_detail(saida, status_norm),
        )

    # Encerrado pelo sistema: exige confirmação explícita antes de reativar
    if status_norm == STATUS_ENCERRADO_SISTEMA:
        registrar_log_leitura_critico(
            sub_base=sub_base,
            username=getattr(user, "username", None),
            origem=origem,
            tipo="saida",
            codigo=saida.codigo,
            resultado="leitura_encerrado_aguardando_confirmacao",
            role=role,
            motoboy_id=motoboy_id,
            id_saida=saida.id_saida,
            origem_app="mobile",
            endpoint="/mobile/scan",
            db=db,
        )
        return JSONResponse(
            status_code=409,
            content={
                "code": "LEITURA_ENCERRADO_SISTEMA",
                "id_saida": saida.id_saida,
                "status_atual": saida.status,
                "motoboy_id": saida.motoboy_id,
                "motoboy_nome": _nome_motoboy_atual(db, saida) or saida.entregador or "",
                "conflito": False,
                "message": "Pedido encerrado pelo sistema. Confirme para abrir nova saída.",
            },
        )

    if status_norm == "ENVIADO_PARA_BASE" or getattr(saida, "repasse_base_id", None) is not None:
        from base_parceira_service import nome_base_repasse

        nome_base = nome_base_repasse(db, getattr(saida, "repasse_base_id", None)) or "a base"
        registrar_log_leitura_critico(
            sub_base=sub_base,
            username=getattr(user, "username", None),
            origem=origem,
            tipo="saida",
            codigo=saida.codigo,
            resultado="enviado_para_base",
            role=role,
            motoboy_id=motoboy_id,
            id_saida=saida.id_saida,
            origem_app="mobile",
            endpoint="/mobile/scan",
            db=db,
        )
        return JSONResponse(
            status_code=409,
            content={
                "code": "ENVIADO_PARA_BASE",
                "id_saida": saida.id_saida,
                "status_atual": saida.status,
                "repasse_base_id": getattr(saida, "repasse_base_id", None),
                "base": nome_base,
                "conflito": False,
                "message": f"Pedido já foi enviado para {nome_base}.",
            },
        )

    # Em rota / saiu:
    # - staff segue sem conflito
    # - mesmo motoboy segue sem conflito
    # - sem titular (motoboy_id nulo) segue leitura normal (reatribui sem conflito)
    # - outro motoboy titular: conflito 409 para confirmar assumir
    if status_norm in (
        STATUS_SAIU_PARA_ENTREGA,
        STATUS_EM_ROTA,
        STATUS_AGUARDANDO_CONFIRMACAO,
        "saiu",
    ):
        if motoboy_id is None:
            # Staff (0–2): pacote com titular → conflito para confirmar assume imediato.
            if saida.motoboy_id is not None and _is_staff_entrega_role(role):
                nome_atual = _nome_motoboy_atual(db, saida) or "outro motoboy"
                registrar_log_leitura_critico(
                    sub_base=sub_base,
                    username=getattr(user, "username", None),
                    origem=origem,
                    tipo="saida",
                    codigo=saida.codigo,
                    resultado="staff_conflito_titular",
                    role=role,
                    motoboy_id=None,
                    id_saida=saida.id_saida,
                    origem_app="mobile",
                    endpoint="/mobile/scan",
                    db=db,
                )
                return JSONResponse(
                    status_code=409,
                    content={
                        "conflito": True,
                        "motoboy_atual": nome_atual,
                        "id_saida": saida.id_saida,
                        "status_atual": status_norm,
                        "staff_assume_imediato": True,
                    },
                )
            qr_result = apply_qr_payload_if_needed(saida, qr_payload_raw, servico)
            if not qr_result.get("updated"):
                return _scan_response_com_qr(
                    {
                        "ok": True,
                        "conflito": False,
                        "ja_existia": True,
                        "entrega": _scan_item_leve(saida, campos_cache=campos_cache),
                    },
                    qr_result,
                )
            saida = _lock_saida_para_scan(db, saida.id_saida, sub_base)
            qr_result = apply_qr_payload_if_needed(saida, qr_payload_raw, servico)
            _garantir_cobranca_owner_saida(db, saida, owner_valor)
            db.commit()
            return _scan_response_com_qr(
                {
                    "ok": True,
                    "conflito": False,
                    "ja_existia": True,
                    "entrega": _scan_item_leve(saida, campos_cache=campos_cache),
                },
                qr_result,
            )
        if saida.motoboy_id == motoboy_id:
            data_operacional = _ctx_data_operacional_saida(db, saida)
            hoje = _hoje_operacional()
            if data_operacional < hoje:
                registrar_log_leitura_critico(
                    sub_base=sub_base,
                    username=getattr(user, "username", None),
                    origem=origem,
                    tipo="saida",
                    codigo=saida.codigo,
                    resultado="leitura_dia_anterior_aguardando_confirmacao",
                    role=role,
                    motoboy_id=motoboy_id,
                    id_saida=saida.id_saida,
                    origem_app="mobile",
                    endpoint="/mobile/scan",
                    db=db,
                )
                return JSONResponse(
                    status_code=409,
                    content={
                        "code": "LEITURA_DIA_ANTERIOR",
                        "id_saida": saida.id_saida,
                        "data_operacional_anterior": data_operacional.isoformat(),
                        "status_atual": saida.status,
                        "motoboy_id": saida.motoboy_id,
                        "motoboy_nome": _nome_motoboy_atual(db, saida) or saida.entregador or "",
                        "conflito": False,
                    },
                )
            # Mesmo motoboy + mesmo dia: devolve a sessão sem recálculo e sem histórico novo.
            qr_result = apply_qr_payload_if_needed(saida, qr_payload_raw, servico)
            if not qr_result.get("updated"):
                sessao, incluiu = _sessao_da_releitura(
                    db,
                    saida,
                    sub_base=sub_base,
                    motoboy_id=motoboy_id,
                    fluxo=fluxo_sessao,
                    user_id=getattr(user, "id", None),
                )
                if incluiu:
                    db.commit()
                return _scan_response_com_qr(
                    {
                        "ok": True,
                        "conflito": False,
                        "ja_existia": True,
                        "entrega": _scan_item_leve(saida, campos_cache=campos_cache),
                        **_scan_session_payload(sessao, ativo=fluxo_sessao, db=db),
                    },
                    qr_result,
                )
            saida = _lock_saida_para_scan(db, saida.id_saida, sub_base)
            qr_result = apply_qr_payload_if_needed(saida, qr_payload_raw, servico)
            _garantir_cobranca_owner_saida(db, saida, owner_valor)
            sessao, _incluiu = _sessao_da_releitura(
                db,
                saida,
                sub_base=sub_base,
                motoboy_id=motoboy_id,
                fluxo=fluxo_sessao,
                user_id=getattr(user, "id", None),
            )
            db.commit()
            return _scan_response_com_qr(
                {
                    "ok": True,
                    "conflito": False,
                    "ja_existia": True,
                    "entrega": _scan_item_leve(saida, campos_cache=campos_cache),
                    **_scan_session_payload(sessao, ativo=fluxo_sessao, db=db),
                },
                qr_result,
            )
        if saida.motoboy_id is not None:
            id_saida_lock = saida.id_saida
            saida = _lock_saida_para_scan(db, id_saida_lock, sub_base)
            status_norm = normalizar_status_saida(saida.status)
            if status_norm in (STATUS_ENTREGUE, STATUS_CANCELADO):
                return JSONResponse(
                    status_code=422,
                    content=_status_finalizado_detail(saida, status_norm),
                )
            if saida.motoboy_id is not None and saida.motoboy_id != motoboy_id:
                _garantir_cobranca_owner_saida(db, saida, owner_valor)
                db.commit()
                nome_atual = _nome_motoboy_atual(db, saida) or "outro motoboy"
                registrar_log_leitura_critico(
                    sub_base=sub_base,
                    username=getattr(user, "username", None),
                    origem=origem,
                    tipo="saida",
                    codigo=saida.codigo,
                    resultado=(
                        "staff_conflito_titular"
                        if _is_staff_entrega_role(role)
                        else "atribuido_a_outro"
                    ),
                    role=role,
                    motoboy_id=motoboy_id,
                    id_saida=saida.id_saida,
                    origem_app="mobile",
                    endpoint="/mobile/scan",
                    db=db,
                )
                return _scan_conflito_outro_titular(
                    nome_atual=nome_atual,
                    id_saida=saida.id_saida,
                    status_atual=status_norm,
                    staff=_is_staff_entrega_role(role),
                )
            if saida.motoboy_id == motoboy_id:
                qr_result = apply_qr_payload_if_needed(saida, qr_payload_raw, servico)
                sessao, incluiu = _sessao_da_releitura(
                    db,
                    saida,
                    sub_base=sub_base,
                    motoboy_id=motoboy_id,
                    fluxo=fluxo_sessao,
                    user_id=getattr(user, "id", None),
                )
                if qr_result.get("updated") or incluiu:
                    _garantir_cobranca_owner_saida(db, saida, owner_valor)
                    db.commit()
                return _scan_response_com_qr(
                    {
                        "ok": True,
                        "conflito": False,
                        "ja_existia": True,
                        "entrega": _scan_item_leve(saida, campos_cache=campos_cache),
                        **_scan_session_payload(sessao, ativo=fluxo_sessao, db=db),
                    },
                    qr_result,
                )
            # sem titular após o lock: segue para reatribuição sem conflito
        # sem titular (motoboy_id nulo): segue para reatribuição sem conflito

    # Coletado / NA_BASE / AUSENTE ou outro: atribuir ao motoboy logado
    saida = _lock_saida_para_scan(db, saida.id_saida, sub_base)
    status_norm = normalizar_status_saida(saida.status)
    if status_norm in (STATUS_ENTREGUE, STATUS_CANCELADO):
        return JSONResponse(
            status_code=422,
            content=_status_finalizado_detail(saida, status_norm),
        )
    if status_norm == "ENVIADO_PARA_BASE" or getattr(saida, "repasse_base_id", None) is not None:
        from base_parceira_service import nome_base_repasse

        nome_base = nome_base_repasse(db, getattr(saida, "repasse_base_id", None)) or "a base"
        return JSONResponse(
            status_code=409,
            content={
                "code": "ENVIADO_PARA_BASE",
                "id_saida": saida.id_saida,
                "status_atual": saida.status,
                "repasse_base_id": getattr(saida, "repasse_base_id", None),
                "base": nome_base,
                "conflito": False,
                "message": f"Pedido já foi enviado para {nome_base}.",
            },
        )
    if status_norm not in (
        STATUS_SAIU_PARA_ENTREGA,
        STATUS_EM_ROTA,
        STATUS_AGUARDANDO_CONFIRMACAO,
        "saiu",
        STATUS_AUSENTE,
    ):
        from hub_flex import flex_aplicavel, registrar_coleta_implicita

        gate = avaliar_prerequisito_saida(
            coleta_habilitada=coleta_habilitada,
            entrada_habilitada=entrada_habilitada,
            saida_existe=True,
            status_norm=status_norm,
            ja_em_rota_ou_saida=False,
            exigir_coleta_antes_da_entrada=exigir_coleta_antes_da_entrada,
            pacote_integrado_flex=flex_aplicavel(saida),
        )
        if gate:
            return JSONResponse(status_code=422, content=gate)
        if status_norm == "aguardando_coleta" and flex_aplicavel(saida):
            registrar_coleta_implicita(
                db,
                saida,
                origem="saida",
                user_id=getattr(user, "id", None),
                status_anterior=status_norm,
            )
    if (
        status_norm in (
            STATUS_SAIU_PARA_ENTREGA,
            STATUS_EM_ROTA,
            STATUS_AGUARDANDO_CONFIRMACAO,
            "saiu",
        )
        and motoboy_id is not None
        and saida.motoboy_id is not None
        and saida.motoboy_id != motoboy_id
    ):
        _garantir_cobranca_owner_saida(db, saida, owner_valor)
        db.commit()
        nome_atual = _nome_motoboy_atual(db, saida) or "outro motoboy"
        registrar_log_leitura_critico(
            sub_base=sub_base,
            username=getattr(user, "username", None),
            origem=origem,
            tipo="saida",
            codigo=saida.codigo,
            resultado=(
                "staff_conflito_titular"
                if _is_staff_entrega_role(role)
                else "atribuido_a_outro"
            ),
            role=role,
            motoboy_id=motoboy_id,
            id_saida=saida.id_saida,
            origem_app="mobile",
            endpoint="/mobile/scan",
            db=db,
        )
        return _scan_conflito_outro_titular(
            nome_atual=nome_atual,
            id_saida=saida.id_saida,
            status_atual=status_norm,
            staff=_is_staff_entrega_role(role),
        )
    qr_result_scan = apply_qr_payload_if_needed(saida, qr_payload_raw, servico)
    motoboy_id_anterior = saida.motoboy_id
    status_anterior = status_norm
    detail_resp: Optional[SaidaDetail] = None
    if motoboy_id is not None:
        motoboy = db.get(Motoboy, motoboy_id)
        if motoboy:
            saida.entregador = _get_motoboy_nome(db, motoboy)
            saida.entregador_id = None
    saida.motoboy_id = motoboy_id
    saida.status = status_scan
    sessao = None
    if motoboy_id is not None and fluxo_sessao:
        sessao = incluir_saida_na_sessao(
            db,
            saida=saida,
            sub_base=sub_base,
            motoboy_id=int(motoboy_id),
            user_id=getattr(user, "id", None),
            flag_ja_validada=True,
        )
    if status_norm == STATUS_AUSENTE:
        raise_if_bloqueado_ausencias(db, saida.id_saida)
        detail_resp = _get_detail_for_saida(db, saida.id_saida)
        if detail_resp:
            detail_resp.tentativa = (detail_resp.tentativa or 1) + 1
        else:
            detail_resp = SaidaDetail(
                id_saida=saida.id_saida,
                id_entregador=motoboy_id,
                status=status_scan,
                tentativa=2,
            )
            db.add(detail_resp)
    _garantir_cobranca_owner_saida(db, saida, owner_valor)
    # Primeira atribuição (sem titular anterior): mesma ação da 1ª saída sem entrada.
    # Só marca "assumir" quando havia outro/mesmo titular (reatribuição real).
    evento_hist = (
        "leitura_saida"
        if fluxo_sessao
        else "scan"
        if motoboy_id_anterior is None
        else "assumir"
    )
    db.add(
        SaidaHistorico(
            id_saida=saida.id_saida,
            evento=evento_hist,
            status_anterior=status_norm,
            status_novo=status_scan,
            motoboy_id_anterior=motoboy_id_anterior,
            motoboy_id_novo=motoboy_id,
            user_id=user.id,
        )
    )
    db.commit()
    # Sem refresh/detail extra: dados já estão no objeto; campos obrigatórios
    # vêm do cache da sub_base em _scan_item_leve.
    houve_atribuicao_ou_progresso = bool(
        motoboy_id is not None
        and (
            motoboy_id_anterior != motoboy_id
            or status_anterior != status_scan
        )
    )
    return _scan_response_com_qr(
        {
            "ok": True,
            "conflito": False,
            "ja_existia": not houve_atribuicao_ou_progresso,
            "entrega": _scan_item_leve(saida, detail_resp, campos_cache=campos_cache),
            **_scan_session_payload(sessao, ativo=fluxo_sessao, db=db),
        },
        qr_result_scan,
    )


@router.post("/entrega/{id_saida}/confirmar-reativacao-encerrado")
def confirmar_reativacao_encerrado_mobile(
    id_saida: int,
    body: ConfirmarNovaSaidaMesmoEntregadorBody = Body(default=ConfirmarNovaSaidaMesmoEntregadorBody()),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_mobile_scan_user),
):
    """Confirma reativação de pedido ENCERRADO_SISTEMA após aviso no scan."""
    sub_base = user.sub_base
    role = int(getattr(user, "role", 0) or 0)
    if not sub_base:
        raise HTTPException(status_code=403, detail="Sub-base não definida.")
    motoboy_id = _motoboy_id_para_scan_actor(db, user)
    status_scan = STATUS_SAIU_PARA_ENTREGA if motoboy_id else "saiu"
    fluxo_sessoes = bool(motoboy_id is not None and fluxo_confirmacao_ativo(db, sub_base))
    if fluxo_sessoes:
        status_scan = STATUS_AGUARDANDO_CONFIRMACAO

    saida = db.scalar(
        select(Saida).where(
            Saida.id_saida == id_saida,
            Saida.sub_base == sub_base,
        )
    )
    if not saida:
        raise HTTPException(status_code=404, detail="Saída não encontrada.")

    status_norm = normalizar_status_saida(saida.status)
    if status_norm != STATUS_ENCERRADO_SISTEMA:
        if _status_esta_finalizado(status_norm):
            return JSONResponse(
                status_code=422,
                content=_status_finalizado_detail(saida, status_norm),
            )
        detail = _get_detail_for_saida(db, saida.id_saida)
        return {
            "ok": True,
            "conflito": False,
            "ja_existia": True,
            "reativado_de_encerrado": False,
            "entrega": _saida_to_item(saida, detail, db=db),
        }

    saida = _lock_saida_para_scan(db, saida.id_saida, sub_base)
    if normalizar_status_saida(saida.status) != STATUS_ENCERRADO_SISTEMA:
        detail = _get_detail_for_saida(db, saida.id_saida)
        return {
            "ok": True,
            "conflito": False,
            "ja_existia": True,
            "reativado_de_encerrado": False,
            "entrega": _saida_to_item(saida, detail, db=db),
        }

    motoboy_id_anterior = saida.motoboy_id
    encerrar_item_da_operacao_anterior(
        db,
        sub_base=sub_base,
        motoboy_id=motoboy_id_anterior,
        id_saida=saida.id_saida,
        motivo="REATRIBUIDO" if motoboy_id_anterior not in (None, motoboy_id) else "NOVO_CICLO_OPERACIONAL",
        user_id=getattr(user, "id", None),
    )
    if motoboy_id is not None:
        motoboy = db.get(Motoboy, motoboy_id)
        if motoboy:
            saida.entregador = _get_motoboy_nome(db, motoboy)
            saida.entregador_id = None
        saida.motoboy_id = motoboy_id
    saida.status = status_scan
    if fluxo_sessoes and motoboy_id is not None:
        incluir_saida_na_sessao(
            db,
            saida=saida,
            sub_base=sub_base,
            motoboy_id=int(motoboy_id),
            user_id=getattr(user, "id", None),
            flag_ja_validada=True,
        )
    owner_valor = _owner_valor_por_sub_base(db, user, sub_base)
    _garantir_cobranca_owner_saida(db, saida, owner_valor)
    db.add(
        SaidaHistorico(
            id_saida=saida.id_saida,
            evento="assumir",
            status_anterior=STATUS_ENCERRADO_SISTEMA,
            status_novo=status_scan,
            motoboy_id_anterior=motoboy_id_anterior,
            motoboy_id_novo=motoboy_id,
            user_id=getattr(user, "id", None),
            payload="reativado_de_encerrado_sistema",
        )
    )
    try:
        db.commit()
        db.refresh(saida)
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="Erro ao confirmar reativação do pedido encerrado.")

    registrar_log_leitura_critico(
        sub_base=sub_base,
        username=getattr(user, "username", None),
        origem=(body.origem or "mobile"),
        tipo="saida",
        codigo=saida.codigo,
        resultado="reativacao_encerrado_confirmada",
        role=role,
        motoboy_id=motoboy_id,
        id_saida=saida.id_saida,
        origem_app="mobile",
        endpoint="/mobile/entrega/{id_saida}/confirmar-reativacao-encerrado",
        db=db,
    )
    detail = _get_detail_for_saida(db, saida.id_saida)
    return {
        "ok": True,
        "conflito": False,
        "ja_existia": False,
        "reativado_de_encerrado": True,
        "entrega": _saida_to_item(saida, detail, db=db),
    }


@router.post("/entrega/{id_saida}/confirmar-nova-saida-mesmo-entregador")
def confirmar_nova_saida_mesmo_entregador_mobile(
    id_saida: int,
    body: ConfirmarNovaSaidaMesmoEntregadorBody = Body(default=ConfirmarNovaSaidaMesmoEntregadorBody()),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_mobile_scan_user),
):
    sub_base = user.sub_base
    role = int(getattr(user, "role", 0) or 0)
    motoboy_id = _motoboy_id_para_scan_actor(db, user)
    if not sub_base:
        raise HTTPException(status_code=403, detail="Sub-base não definida.")

    saida = db.scalar(
        select(Saida).where(
            Saida.id_saida == id_saida,
            Saida.sub_base == sub_base,
        )
    )
    if not saida:
        raise HTTPException(status_code=404, detail="Saída não encontrada.")

    status_norm = normalizar_status_saida(saida.status)
    if _status_esta_finalizado(status_norm):
        registrar_log_leitura_critico(
            sub_base=sub_base,
            username=getattr(user, "username", None),
            origem="desconhecida",
            tipo="saida",
            codigo=saida.codigo,
            resultado="bloqueio_status_finalizado",
            role=role,
            motoboy_id=motoboy_id,
            id_saida=saida.id_saida,
            origem_app="mobile",
            endpoint="/mobile/entrega/{id_saida}/confirmar-nova-saida-mesmo-entregador",
        )
        return JSONResponse(
            status_code=422,
            content={
                "code": "STATUS_FINALIZADO",
                "id_saida": saida.id_saida,
                "status_atual": saida.status,
                "message": f"Pedido com status finalizado: {saida.status}.",
            },
        )

    if motoboy_id is not None and saida.motoboy_id is not None and saida.motoboy_id != motoboy_id:
        nome_atual = _nome_motoboy_atual(db, saida) or "outro motoboy"
        return JSONResponse(
            status_code=409,
            content={
                "code": "TROCA_ENTREGADOR",
                "conflito": True,
                "motoboy_atual": nome_atual,
                "id_saida": saida.id_saida,
            },
        )

    data_operacional_anterior = _ctx_data_operacional_saida(db, saida)
    hoje = _hoje_operacional()
    if data_operacional_anterior >= hoje:
        registrar_log_leitura_critico(
            sub_base=sub_base,
            username=getattr(user, "username", None),
            origem="desconhecida",
            tipo="saida",
            codigo=saida.codigo,
            resultado="duplicado",
            role=role,
            motoboy_id=motoboy_id,
            id_saida=saida.id_saida,
            origem_app="mobile",
            endpoint="/mobile/entrega/{id_saida}/confirmar-nova-saida-mesmo-entregador",
        )
        detail = _get_detail_for_saida(db, saida.id_saida)
        return {"ok": True, "conflito": False, "ja_existia": True, "entrega": _saida_to_item(saida, detail, db=db)}

    payload_hist = _payload_nova_saida_mesmo_entregador(
        data_operacional_anterior=data_operacional_anterior,
        data_operacional_nova=hoje,
        id_motoboy=saida.motoboy_id,
        confirmado_por=getattr(user, "username", None),
        origem=(body.origem or "mobile"),
    )
    fluxo_sessoes = bool(saida.motoboy_id is not None and fluxo_confirmacao_ativo(db, sub_base))
    from saida_sessao_service import aplicar_nova_saida_mesmo_entregador

    sessao = aplicar_nova_saida_mesmo_entregador(
        db,
        saida=saida,
        sub_base=sub_base,
        user_id=getattr(user, "id", None),
        payload_historico=payload_hist,
        fluxo_ativo=fluxo_sessoes,
    )
    try:
        db.commit()
        db.refresh(saida)
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="Erro ao confirmar nova saída.")

    registrar_log_leitura_critico(
        sub_base=sub_base,
        username=getattr(user, "username", None),
        origem="desconhecida",
        tipo="saida",
        codigo=saida.codigo,
        resultado="nova_saida_mesmo_entregador_confirmada",
        role=role,
        motoboy_id=motoboy_id,
        id_saida=saida.id_saida,
        origem_app="mobile",
        endpoint="/mobile/entrega/{id_saida}/confirmar-nova-saida-mesmo-entregador",
    )
    detail = _get_detail_for_saida(db, saida.id_saida)
    return {
        "ok": True,
        "conflito": False,
        "ja_existia": False,
        "entrega": _saida_to_item(saida, detail, db=db),
        **_scan_session_payload(sessao, ativo=fluxo_sessoes, db=db),
    }


# ============================================================
# DELETE /mobile/entrega/{id}
# ============================================================
@router.delete("/entrega/{id_saida}", status_code=204)
def deletar_entrega_mobile(
    id_saida: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """
    Remove a leitura de saída do próprio motoboy pela regra unificada
    (só enquanto o pacote não avançou).
    """
    # Garante escopo do motoboy antes da regra unificada.
    _get_saida_for_motoboy(db, id_saida, user.motoboy_id, user.sub_base)
    try:
        from leitura_remocao_service import remover_leitura_por_id

        remover_leitura_por_id(
            db,
            sub_base=user.sub_base or "",
            current_user=user,
            id_saida=id_saida,
            fluxo_esperado="saida",
            motivo="Remoção de leitura pelo app do entregador",
        )
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="Erro ao deletar saída.")
    return


# ============================================================
# POST /mobile/entrega/{id}/desatribuir
# ============================================================
@router.post("/entrega/{id_saida}/desatribuir")
def desatribuir_entrega(
    id_saida: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """Remove atribuição: motoboy_id = null. Apenas para entregas do próprio motoboy."""
    s = _get_saida_for_motoboy(db, id_saida, user.motoboy_id, user.sub_base)
    status_norm = normalizar_status_saida(s.status)
    if _status_esta_finalizado(status_norm):
        raise HTTPException(status_code=422, detail=_status_finalizado_detail(s, status_norm))
    db.add(
        SaidaHistorico(
            id_saida=s.id_saida,
            evento="desatribuido",
            status_anterior=s.status,
            status_novo=s.status,
            motoboy_id_anterior=s.motoboy_id,
            motoboy_id_novo=None,
            user_id=user.id,
        )
    )
    encerrar_item_da_operacao_anterior(
        db,
        sub_base=user.sub_base,
        motoboy_id=s.motoboy_id,
        id_saida=id_saida,
        motivo="DESATRIBUIDO",
        user_id=getattr(user, "id", None),
    )
    s.motoboy_id = None
    db.commit()
    return {"ok": True, "id_saida": id_saida}


# ============================================================
# POST /mobile/entrega/{id}/assumir
# ============================================================
@router.post("/entrega/{id_saida}/assumir")
def assumir_entrega(
    id_saida: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_entrega_actor),
):
    """
    Motoboy: reatribui para si (pode exigir aceite do origem).
    Staff: assume imediato para o Motoboy operacional (crédito ao admin/operador).
    """
    s = db.get(Saida, id_saida)
    if not s or s.sub_base != user.sub_base:
        raise HTTPException(status_code=404, detail="Entrega não encontrada.")
    status_norm = normalizar_status_saida(s.status)
    if status_norm == STATUS_CANCELADO:
        raise HTTPException(status_code=422, detail=_status_finalizado_detail(s, status_norm))
    if _status_esta_finalizado(status_norm) and status_norm != STATUS_ENTREGUE:
        raise HTTPException(status_code=422, detail=_status_finalizado_detail(s, status_norm))
    if status_norm == "ENVIADO_PARA_BASE" or getattr(s, "repasse_base_id", None) is not None:
        from base_parceira_service import nome_base_repasse

        nome_base = nome_base_repasse(db, getattr(s, "repasse_base_id", None)) or "a base"
        raise HTTPException(
            status_code=409,
            detail={
                "code": "ENVIADO_PARA_BASE",
                "id_saida": s.id_saida,
                "message": f"Pedido já foi enviado para {nome_base}.",
            },
        )

    role = _role_int(user)
    staff = _is_staff_entrega_role(role)
    owner_valor = _owner_valor_por_sub_base(db, user, user.sub_base or "")

    if staff:
        destino_id = int(getattr(user, "motoboy_id", 0) or 0)
        if destino_id <= 0:
            from motoboy_operacional_service import attach_motoboy_operacional_to_user

            destino_id = attach_motoboy_operacional_to_user(db, user)
        if s.motoboy_id is not None and int(s.motoboy_id) == destino_id and status_norm != STATUS_ENTREGUE:
            _garantir_cobranca_owner_saida(db, s, owner_valor)
            db.commit()
            return {"ok": True, "id_saida": id_saida, "staff": True, "motoboy_id": destino_id}
        if status_norm == STATUS_AUSENTE:
            raise_if_bloqueado_ausencias(db, id_saida)
        antigo = s.motoboy_id
        from saida_transferencia_service import (
            notificar_atribuicao_pacote,
            obsolecer_pendencias_da_saida,
        )

        obsolecer_pendencias_da_saida(
            db, id_saida=id_saida, user_id=getattr(user, "id", None)
        )
        if antigo is not None and int(antigo) != destino_id:
            encerrar_item_da_operacao_anterior(
                db,
                sub_base=user.sub_base,
                motoboy_id=antigo,
                id_saida=id_saida,
                motivo="REATRIBUIDO",
                user_id=getattr(user, "id", None),
            )
            autor = (getattr(user, "username", None) or "Operação").strip() or "Operação"
            notificar_atribuicao_pacote(
                db,
                sub_base=user.sub_base or "",
                saida=s,
                autor=autor,
                motoboy_destino_id=destino_id,
                motoboy_origem_id=int(antigo),
                dedupe_suffix=f"staff:{getattr(user, 'id', 0)}",
            )
            try:
                from rota_carga_aviso_service import avisar_mudanca_carga_rota

                avisar_mudanca_carga_rota(
                    db,
                    sub_base=user.sub_base,
                    id_saida=id_saida,
                    codigo=(getattr(s, "codigo", None) or "").strip() or str(id_saida),
                    motoboy_anterior_id=antigo,
                    motoboy_novo_id=destino_id,
                    ator_user_id=getattr(user, "id", None),
                    ator_motoboy_id=destino_id,
                    status_anterior=status_norm,
                )
            except Exception:
                logger.exception("aviso_carga_rota_assumir_staff_failed id_saida=%s", id_saida)

        motoboy = db.get(Motoboy, destino_id)
        s.motoboy_id = destino_id
        s.entregador = (
            (getattr(user, "username", None) or "").strip()
            or (getattr(motoboy, "documento", None) or "").strip()
            or "Operação"
        )
        s.entregador_id = None
        if status_norm == STATUS_ENTREGUE:
            s.data_hora_entrega = None
        s.status = STATUS_SAIU_PARA_ENTREGA
        status_novo = STATUS_SAIU_PARA_ENTREGA
        detail = _get_detail_for_saida(db, id_saida)
        if detail:
            detail.status = status_novo
            detail.id_entregador = destino_id
            if status_norm in (STATUS_AUSENTE, STATUS_ENTREGUE):
                detail.tentativa = (detail.tentativa or 1) + 1
        db.add(
            SaidaHistorico(
                id_saida=id_saida,
                evento="reatribuicao",
                status_anterior=status_norm,
                status_novo=status_novo,
                motoboy_id_anterior=antigo,
                motoboy_id_novo=destino_id,
                user_id=user.id,
            )
        )
        _garantir_cobranca_owner_saida(db, s, owner_valor)
        db.commit()
        registrar_log_leitura_critico(
            sub_base=getattr(user, "sub_base", None),
            username=getattr(user, "username", None),
            origem="manual",
            tipo="saida",
            codigo=s.codigo,
            resultado="staff_assumiu",
            role=getattr(user, "role", None),
            motoboy_id=destino_id,
            id_saida=s.id_saida,
            origem_app="mobile",
            endpoint="/mobile/entrega/{id_saida}/assumir",
        )
        return {"ok": True, "id_saida": id_saida, "staff": True, "motoboy_id": destino_id}

    # ——— Motoboy ———
    if status_norm == STATUS_ENTREGUE and s.motoboy_id == user.motoboy_id:
        _garantir_cobranca_owner_saida(db, s, owner_valor)
        db.commit()
        return {"ok": True, "id_saida": id_saida}
    if s.motoboy_id == user.motoboy_id:
        _garantir_cobranca_owner_saida(db, s, owner_valor)
        db.commit()
        return {"ok": True, "id_saida": id_saida}

    if status_norm == STATUS_AUSENTE:
        raise_if_bloqueado_ausencias(db, id_saida)
    antigo = s.motoboy_id
    if antigo is not None and antigo != user.motoboy_id:
        from saida_transferencia_service import (
            obsolecer_pendencias_da_saida,
            tentar_gate_reatribuicao,
        )

        tentar_gate_reatribuicao(
            db,
            saida=s,
            sub_base=user.sub_base or "",
            motoboy_destino_id=int(user.motoboy_id),
            solicitante_user_id=getattr(user, "id", None),
            solicitante_motoboy_id=getattr(user, "motoboy_id", None),
            solicitante_role=getattr(user, "role", None),
        )
        obsolecer_pendencias_da_saida(
            db, id_saida=id_saida, user_id=getattr(user, "id", None)
        )
    encerrar_item_da_operacao_anterior(
        db,
        sub_base=user.sub_base,
        motoboy_id=antigo,
        id_saida=id_saida,
        motivo="REATRIBUIDO",
        user_id=getattr(user, "id", None),
    )
    s.motoboy_id = user.motoboy_id
    motoboy = db.get(Motoboy, user.motoboy_id)
    if motoboy:
        s.entregador = _get_motoboy_nome(db, motoboy)
        s.entregador_id = None
    fluxo_sessoes = fluxo_confirmacao_ativo(db, user.sub_base or "")
    if status_norm == STATUS_ENTREGUE and not fluxo_sessoes:
        s.status = STATUS_EM_ROTA
        s.data_hora_entrega = None
        status_novo = STATUS_EM_ROTA
    elif fluxo_sessoes:
        if status_norm == STATUS_ENTREGUE:
            s.data_hora_entrega = None
        s.status = STATUS_AGUARDANDO_CONFIRMACAO
        status_novo = STATUS_AGUARDANDO_CONFIRMACAO
        incluir_saida_na_sessao(
            db,
            saida=s,
            sub_base=user.sub_base,
            motoboy_id=int(user.motoboy_id),
            user_id=getattr(user, "id", None),
            flag_ja_validada=True,
        )
    else:
        s.status = STATUS_SAIU_PARA_ENTREGA
        status_novo = STATUS_SAIU_PARA_ENTREGA
    if status_norm in (STATUS_AUSENTE, STATUS_ENTREGUE):
        detail = _get_detail_for_saida(db, id_saida)
        if detail:
            detail.status = status_novo
            detail.id_entregador = user.motoboy_id
            detail.tentativa = (detail.tentativa or 1) + 1
        else:
            db.add(
                SaidaDetail(
                    id_saida=id_saida,
                    id_entregador=user.motoboy_id,
                    status=status_novo,
                    tentativa=2,
                )
            )
    db.add(
        SaidaHistorico(
            id_saida=id_saida,
            evento="reatribuicao",
            status_anterior=status_norm,
            status_novo=status_novo,
            motoboy_id_anterior=antigo,
            motoboy_id_novo=user.motoboy_id,
            user_id=user.id,
        )
    )
    if antigo is not None and antigo != user.motoboy_id:
        try:
            from rota_carga_aviso_service import avisar_mudanca_carga_rota

            avisar_mudanca_carga_rota(
                db,
                sub_base=user.sub_base,
                id_saida=id_saida,
                codigo=(getattr(s, "codigo", None) or "").strip() or str(id_saida),
                motoboy_anterior_id=antigo,
                motoboy_novo_id=user.motoboy_id,
                ator_user_id=getattr(user, "id", None),
                ator_motoboy_id=getattr(user, "motoboy_id", None),
                status_anterior=status_norm,
            )
        except Exception:
            logger.exception("aviso_carga_rota_assumir_failed id_saida=%s", id_saida)
    _garantir_cobranca_owner_saida(db, s, owner_valor)
    db.commit()
    if antigo is not None and antigo != user.motoboy_id:
        registrar_log_leitura_critico(
            sub_base=getattr(user, "sub_base", None),
            username=getattr(user, "username", None),
            origem="manual",
            tipo="saida",
            codigo=s.codigo,
            resultado="assumiu_de_outro",
            role=getattr(user, "role", None),
            motoboy_id=getattr(user, "motoboy_id", None),
            id_saida=s.id_saida,
            origem_app="mobile",
            endpoint="/mobile/entrega/{id_saida}/assumir",
        )
    return {"ok": True, "id_saida": id_saida}


# ============================================================
# PRD-013 — transferências pendentes (origem)
# ============================================================
@router.get("/transferencias/pendentes")
def listar_transferencias_pendentes(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_motoboy),
):
    from saida_transferencia_service import pendentes_resumo_origem

    sub_base = user.sub_base or ""
    return {
        "items": pendentes_resumo_origem(
            db, motoboy_id=int(user.motoboy_id), sub_base=sub_base
        )
    }


@router.post("/transferencias/{transferencia_id}/aceitar")
def aceitar_transferencia_mobile(
    transferencia_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_motoboy),
):
    from saida_transferencia_service import aceitar_transferencia

    return aceitar_transferencia(
        db,
        transferencia_id=transferencia_id,
        motoboy_id=int(user.motoboy_id),
        sub_base=user.sub_base or "",
        user_id=getattr(user, "id", None),
    )


@router.post("/transferencias/{transferencia_id}/recusar")
def recusar_transferencia_mobile(
    transferencia_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_motoboy),
):
    from saida_transferencia_service import recusar_transferencia

    return recusar_transferencia(
        db,
        transferencia_id=transferencia_id,
        motoboy_id=int(user.motoboy_id),
        sub_base=user.sub_base or "",
        user_id=getattr(user, "id", None),
    )


# ============================================================
# POST /mobile/staff/motoboy-operacional/ensure
# ============================================================
@router.post("/staff/motoboy-operacional/ensure")
def ensure_staff_motoboy_operacional(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Cria ou reativa o Motoboy operacional do staff (roles 0–2) para carga/crédito."""
    from motoboy_operacional_service import ensure_motoboy_operacional_with_meta

    role = _role_int(user)
    if not _is_staff_entrega_role(role):
        raise HTTPException(status_code=403, detail="Somente root/admin/operador.")
    sub_base = (getattr(user, "sub_base", None) or "").strip()
    if not sub_base:
        raise HTTPException(status_code=403, detail="Sub-base não definida.")
    meta = ensure_motoboy_operacional_with_meta(db, user=user, sub_base=sub_base)
    db.commit()
    return meta
