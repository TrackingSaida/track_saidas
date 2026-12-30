from __future__ import annotations

import datetime
import re
import time
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional, List, Literal, Dict, Tuple, Any

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from db import get_db
from auth import get_current_user
from models import Coleta, Entregador, BasePreco, User, Saida, Owner, BaseFechamento
from models import OwnerCobrancaItem, SaidaHistorico, SaidaDetail, Motoboy
from leitura_manual_auth import ensure_lancar_avulso_allowed
from saidas_routes import _gerar_codigo_avulso, _normalizar_label_avulso
from coleta_a_coletar_service import hoje_operacao
from coleta_operacional_service import (
    agregar_leitura,
    atualizar_status_execucao,
    exigir_dia_programado,
    exigir_modo,
    exigir_pode_marcar_sem_volume,
    obter_ou_criar_execucao,
    resolver_base,
    resolver_executor,
)
from models import ColetaExecucaoParticipante
from coleta_leituras_service import obter_totais_por_nome_base
from pacote_g_categorias import garantir_categoria_padrao, normalizar_g_categorias
from coleta_client_action_service import (
    claim_client_action,
    completar_client_action,
)
from entrega_audit_log import norm_client_action_id


router = APIRouter(prefix="/coletas", tags=["Coletas"])

# ============================================================
# MODELOS
# ============================================================

class ItemLote(BaseModel):
    codigo: str = Field(min_length=1)
    servico: str = Field(
        min_length=1,
        description="shopee | ml | mercado_livre | mercado livre | avulso"
    )
    qr_payload_raw: Optional[str] = None  # Payload bruto do QR (ML) para etiqueta
    is_grande: bool = False  # Marcar pacote como G (Grande) ao criar a saída


class ColetaLoteIn(BaseModel):
    base: str = Field(min_length=1)
    itens: List[ItemLote] = Field(min_length=1)
    entregador_id: Optional[int] = None
    # Dia operacional (YYYY-MM-DD). Omitido = hoje. Passado: só roles 0–2.
    data_operacao: Optional[date] = None


class ColetaLancarAvulsoIn(BaseModel):
    base: str = Field(min_length=1)
    identificacao: Optional[str] = Field(default=None, max_length=32)
    quantidade: int = Field(default=1, ge=1, le=50)
    campos: Optional[Dict[str, Any]] = None
    # Foto(s) opcionais; obrigatórias se a política global ou o motoboy exigir.
    foto_object_key: Optional[str] = Field(default=None, max_length=500)
    foto_object_keys: Optional[List[str]] = None
    photo_id: Optional[str] = Field(default=None, max_length=80)
    photo_ids: Optional[List[Optional[str]]] = None
    data_operacao: Optional[date] = None


class ColetaImportConfirmIn(BaseModel):
    base: str = Field(min_length=1)
    data_operacao: Optional[date] = None
    linhas: List[Dict[str, Any]] = Field(default_factory=list, max_length=2000)


class ColetaImportGeocodeIn(BaseModel):
    id_saidas: List[int] = Field(default_factory=list, max_length=50)


class ResumoLote(BaseModel):
    inseridos: int
    duplicados: int
    codigos_duplicados: List[str]
    contagem: Dict[str, int]
    precos: Dict[str, str]
    total: str


class ColetaGCategoriaIn(BaseModel):
    categoria_g_id: int
    shopee: int = Field(default=0, ge=0)
    ml: int = Field(default=0, ge=0)
    avulso: int = Field(default=0, ge=0)


class ColetaManualCreate(BaseModel):
    data: date
    base: str = Field(min_length=1)
    shopee: int = Field(default=0, ge=0)
    mercado_livre: int = Field(default=0, ge=0)
    avulso: int = Field(default=0, ge=0)
    pacotes_g: int = Field(default=0, ge=0)
    g_shopee: int = Field(default=0, ge=0)
    g_ml: int = Field(default=0, ge=0)
    g_avulso: int = Field(default=0, ge=0)
    g_categorias: Optional[List[ColetaGCategoriaIn]] = None


class ColetaManualUpdate(BaseModel):
    shopee: Optional[int] = Field(default=None, ge=0)
    mercado_livre: Optional[int] = Field(default=None, ge=0)
    avulso: Optional[int] = Field(default=None, ge=0)
    pacotes_g: Optional[int] = Field(default=None, ge=0)
    g_shopee: Optional[int] = Field(default=None, ge=0)
    g_ml: Optional[int] = Field(default=None, ge=0)
    g_avulso: Optional[int] = Field(default=None, ge=0)
    g_categorias: Optional[List[ColetaGCategoriaIn]] = None


class ColetaOut(BaseModel):
    id_coleta: int
    timestamp: datetime.datetime
    base: str
    sub_base: str
    username_entregador: str
    shopee: int
    mercado_livre: int
    avulso: int
    valor_total: Decimal
    origem: str = "codigo"
    pacotes_g: int = 0
    g_shopee: int = 0
    g_ml: int = 0
    g_avulso: int = 0
    g_categorias: Optional[Dict[str, Dict[str, int]]] = None
    model_config = ConfigDict(from_attributes=True)

ColetaOut.model_rebuild()


class SaidaCriadaLote(BaseModel):
    codigo: str
    id_saida: int


class TotaisColetaBase(BaseModel):
    total: int = 0
    shopee: int = 0
    mercado_livre: int = 0
    avulso: int = 0


class LoteResponse(BaseModel):
    coleta: Optional[ColetaOut] = None
    resumo: ResumoLote
    saidas_criadas: List[SaidaCriadaLote] = Field(default_factory=list)
    totais: Optional[TotaisColetaBase] = None
    qr_atualizado: bool = False
    qr_alerta: bool = False
    qr_alerta_mensagem: Optional[str] = None
    codigos_qr_atualizados: List[str] = Field(default_factory=list)
    idempotente: bool = False


class ColetaAvulsoSaidaOut(BaseModel):
    id_saida: int
    codigo: str
    servico: str
    status: str


class ColetaLancarAvulsoOut(BaseModel):
    quantidade_criada: int
    codigos: List[str]
    saidas: List[ColetaAvulsoSaidaOut]
    coleta: ColetaOut
    mensagem: str
    totais: Optional[TotaisColetaBase] = None
    lote_id: Optional[int] = None
    labels: List[str] = Field(default_factory=list)
    idempotente: bool = False


# ============================================================
# HELPERS
# ============================================================

def _decimal(v) -> Decimal:
    try:
        return Decimal(str(v or 0))
    except Exception:
        return Decimal("0")


def _fmt_money(d: Decimal) -> str:
    return f"{d.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}"


def _normalize_servico(raw: str) -> Literal["shopee", "mercado_livre", "avulso"]:
    s = (raw or "").strip().lower()
    if s == "shopee":
        return "shopee"
    if s in {"ml", "mercado livre", "mercado_livre"}:
        return "mercado_livre"
    return "avulso"


def _servico_label_for_saida(s: Literal["shopee", "mercado_livre", "avulso"]) -> str:
    return "Mercado Livre" if s == "mercado_livre" else s


def _should_store_qr_payload_raw(servico: str, qr_raw: Optional[str]) -> bool:
    """Compat: delega ao helper compartilhado."""
    from qr_payload_utils import should_store_qr_payload_raw

    return should_store_qr_payload_raw(servico, qr_raw)


def _normalize_item_coleta(item: ItemLote) -> ItemLote:
    """
    Revalida código/serviço com a mesma regra de entrada/saída.
    Ignora o `servico` enviado pelo cliente (mobile antigo pode marcar
    qualquer numérico 10+ dígitos como Mercado Livre).
    """
    from codigo_normalizer import canonicalize_servico, normalize_codigo

    raw_codigo = (item.codigo or "").strip()
    if not raw_codigo:
        raise HTTPException(422, "Código inválido.")

    codigo_norm, servico_norm, qr_from_norm = normalize_codigo(
        raw_codigo, strict_qr=False
    )
    if codigo_norm is None or servico_norm is None:
        qr_try = (getattr(item, "qr_payload_raw", None) or "").strip()
        if qr_try and qr_try != raw_codigo:
            codigo_norm, servico_norm, qr_from_norm = normalize_codigo(
                qr_try, strict_qr=False
            )

    if codigo_norm is None or servico_norm is None:
        raise HTTPException(
            422,
            f"Código inválido: '{raw_codigo}'. Use etiqueta Shopee, Mercado Livre, "
            "telefone válido ou AVULSO-*.",
        )

    qr_raw = getattr(item, "qr_payload_raw", None) or qr_from_norm
    qr_clean = qr_raw.strip() if isinstance(qr_raw, str) and qr_raw.strip() else None
    return ItemLote(
        codigo=codigo_norm,
        servico=canonicalize_servico(servico_norm),
        qr_payload_raw=qr_clean,
        is_grande=bool(getattr(item, "is_grande", False)),
    )

def _sub_base_from_token_or_422(user: User) -> str:
    """
    Novo contrato: sub_base vem no JWT (auth stateless).
    """
    sb = getattr(user, "sub_base", None)
    if not sb:
        raise HTTPException(422, "Usuário sem sub_base definida.")
    return sb


def _role_int(user: User) -> int:
    try:
        return int(getattr(user, "role", -1))
    except (TypeError, ValueError):
        return -1


def _resolver_data_operacao_leitura(user: User, data_operacao: Optional[date]) -> date:
    """
    Resolve o dia de negócio da leitura por código.
    - Omitido / hoje: qualquer perfil permitido no endpoint.
    - Passado: somente roles 0–2.
    - Futuro: rejeitado.
    """
    hoje = hoje_operacao()
    dia = data_operacao or hoje
    if dia > hoje:
        raise HTTPException(422, "Não é permitido lançar coleta em data futura.")
    if dia < hoje and _role_int(user) not in (0, 1, 2):
        raise HTTPException(403, "O usuário pode lançar coleta somente no dia atual.")
    return dia


def _timestamp_na_data(data_operacao: date) -> datetime.datetime:
    """Timestamp no dia informado com a hora atual (fechamento agrupa por timestamp.date())."""
    agora = datetime.datetime.now()
    return datetime.datetime.combine(data_operacao, agora.time().replace(microsecond=0))


def _resolve_entregador_info(db: Session, user: User) -> Tuple[str, str, str, Optional[int]]:
    """
    Objetivo: reduzir consultas.
    - Primeiro usa o que já vem do JWT (sub_base + username).
    - Opcionalmente consulta Entregador 1x para validar ativo e pegar 'nome'.
    - Não faz fallback para tabela User (isso era custo antigo do auth).
    """
    sub_base = _sub_base_from_token_or_422(user)
    username = getattr(user, "username", None) or "Sistema"

    # Se existir Entregador, valida ativo e melhora o nome exibido
    ent = db.scalar(
        select(Entregador).where(Entregador.username_entregador == username)
    )
    if ent:
        if hasattr(ent, "ativo") and not ent.ativo:
            raise HTTPException(403, "Entregador inativo.")
        if getattr(ent, "sub_base", None):
            sub_base = ent.sub_base  # mantém compatibilidade se a verdade estiver no Entregador
        entregador_nome = (getattr(ent, "nome", None) or ent.username_entregador)
        return sub_base, entregador_nome, ent.username_entregador, ent.id_entregador

    # Sem Entregador cadastrado: usa JWT
    return sub_base, username, username, None


# ============================================================
# CACHE BasePreco (TTL curto, por-processo)
# ============================================================
_BASE_PRECO_CACHE_TTL_S = 120.0
_base_preco_cache: Dict[Tuple[str, str], Tuple[float, Decimal, Decimal, Decimal]] = {}


def _buscar_base_preco(db: Session, sub_base: str, base: str) -> Optional[BasePreco]:
    nome = (base or "").strip()
    precos = db.scalar(
        select(BasePreco).where(BasePreco.sub_base == sub_base, BasePreco.base == nome)
    )
    if precos is None and nome.startswith("#"):
        try:
            id_base = int(nome[1:])
        except ValueError:
            id_base = None
        if id_base:
            precos = db.scalar(
                select(BasePreco).where(BasePreco.sub_base == sub_base, BasePreco.id_base == id_base)
            )
    return precos


def _nome_canonico_base(db: Session, sub_base: str, base: str) -> str:
    """Usa o nome do cadastro. `#id` vira o nome operacional da mesma sub_base."""
    precos = _buscar_base_preco(db, sub_base, base)
    if precos is None:
        raise HTTPException(
            404,
            f"Tabela de preços não encontrada para sub_base={sub_base!r} e base={base!r}."
        )
    nome = (precos.base or "").strip()
    return nome or f"Seller {int(precos.id_base)}"


def _get_precos_cached(db: Session, sub_base: str, base: str) -> Tuple[Decimal, Decimal, Decimal]:
    """
    Evita SELECT repetido de BasePreco quando o usuário faz vários lotes na mesma base.
    TTL curto para tolerar atualizações.
    """
    key = (sub_base, base)
    now = time.time()
    hit = _base_preco_cache.get(key)
    if hit and hit[0] > now:
        _, p_shopee, p_ml, p_avulso = hit
        return p_shopee, p_ml, p_avulso

    precos = _buscar_base_preco(db, sub_base, base)
    if not precos:
        raise HTTPException(
            404,
            f"Tabela de preços não encontrada para sub_base={sub_base!r} e base={base!r}."
        )

    p_shopee = _decimal(precos.shopee)
    p_ml = _decimal(precos.ml)
    p_avulso = _decimal(precos.avulso)

    _base_preco_cache[key] = (now + _BASE_PRECO_CACHE_TTL_S, p_shopee, p_ml, p_avulso)
    return p_shopee, p_ml, p_avulso


# ============================================================
# REPROCESSAMENTO DE COLETA
# ============================================================

def recalcular_coleta(db: Session, id_coleta: int, *, commit: bool = True):
    coleta = db.get(Coleta, id_coleta)
    if not coleta:
        raise HTTPException(404, f"Coleta {id_coleta} não encontrada.")

    saidas = db.scalars(select(Saida).where(Saida.id_coleta == id_coleta)).all()
    if not saidas:
        raise HTTPException(400, "Nenhuma saída vinculada à coleta.")

    count = {"shopee": 0, "mercado_livre": 0, "avulso": 0}

    for s in saidas:
        serv = (s.servico or "").lower().replace("_", " ").strip()
        if serv == "shopee":
            count["shopee"] += 1
        elif serv.startswith("mercado"):
            count["mercado_livre"] += 1
        else:
            count["avulso"] += 1

    p_shopee, p_ml, p_avulso = _get_precos_cached(db, coleta.sub_base, coleta.base)

    total = (
        _decimal(count["shopee"]) * p_shopee +
        _decimal(count["mercado_livre"]) * p_ml +
        _decimal(count["avulso"]) * p_avulso
    ).quantize(Decimal("0.01"))

    coleta.shopee = count["shopee"]
    coleta.mercado_livre = count["mercado_livre"]
    coleta.avulso = count["avulso"]
    coleta.valor_total = total

    try:
        from perf_instrumentation import note_recalc

        note_recalc(rows=len(saidas))
    except Exception:
        pass

    if commit:
        db.commit()
        db.refresh(coleta)
    return coleta


# ============================================================
# POST /coletas/lote
# ============================================================

@router.post("/lote", response_model=LoteResponse, status_code=201)
def registrar_coleta_em_lote(
    payload: ColetaLoteIn,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    x_client_action_id: Optional[str] = Header(None, alias="X-Client-Action-Id"),
):
    # 1) Resolve sub_base + entregador: prioriza payload.entregador_id, senão JWT
    sub_base = _sub_base_from_token_or_422(current_user)
    payload.base = _nome_canonico_base(db, sub_base, payload.base)
    client_action_id = norm_client_action_id(x_client_action_id)
    first_codigo = (payload.itens[0].codigo if payload.itens else None) or None
    claim, replay = claim_client_action(
        db,
        sub_base=sub_base,
        client_action_id=client_action_id,
        base=payload.base,
        codigo=first_codigo,
    )
    if claim == "replay" and replay is not None:
        response.status_code = 200
        return LoteResponse.model_validate(replay)
    if claim == "in_progress":
        raise HTTPException(
            409,
            detail={
                "code": "COLETA_LOTE_EM_ANDAMENTO",
                "message": "Esta leitura ainda está sendo processada. Aguarde e tente de novo.",
            },
        )

    exigir_modo(db, sub_base, "codigo")
    data_operacao = _resolver_data_operacao_leitura(current_user, payload.data_operacao)
    if payload.entregador_id is not None:
        ent = db.get(Entregador, payload.entregador_id)
        if not ent or ent.sub_base != sub_base:
            raise HTTPException(422, "Entregador não encontrado ou não pertence à sua base.")
        if hasattr(ent, "ativo") and not ent.ativo:
            raise HTTPException(403, "Entregador inativo.")
        entregador_nome = (getattr(ent, "nome", None) or ent.username_entregador) or ""
        username_entregador = ent.username_entregador or ""
        entregador_id = ent.id_entregador
    else:
        sub_base, entregador_nome, username_entregador, entregador_id = _resolve_entregador_info(db, current_user)

    # Retroativo: bloqueia se o dia já está em fechamento gerado.
    if data_operacao < hoje_operacao():
        from coleta_operacional_routes import _garantir_nao_fechado
        from coleta_operacional_service import resolver_executor as _resolver_executor_op
        _, motoboy_id_chk = _resolver_executor_op(db, current_user)
        _garantir_nao_fechado(
            db,
            sub_base=sub_base,
            base_nome=payload.base.strip(),
            data_operacao=data_operacao,
            motoboy_id=motoboy_id_chk,
        )

    # 2) preços BasePreco para valores de entradas da coleta (valor_total e resumo)
    p_shopee, p_ml, p_avulso = _get_precos_cached(db, sub_base, payload.base)

    # 3) valor de cobrança do admin ao owner: somente Owner.valor (nunca BasePreco como fallback)
    owner = db.scalar(select(Owner).where(Owner.sub_base == sub_base))
    valor_cobranca_owner = _decimal(getattr(owner, "valor", 0)) if owner else Decimal("0")

    # 4) Normaliza códigos/serviço (mesma regra de entrada/saída) e detecta
    #    duplicados no próprio payload. Não confiar no `servico` do cliente —
    #    mobile antigo classifica qualquer \d{10,} como Mercado Livre.
    itens_normalizados: List[ItemLote] = []
    seen = set()
    for it in payload.itens:
        item_norm = _normalize_item_coleta(it)
        if item_norm.codigo in seen:
            raise HTTPException(409, f"Código '{item_norm.codigo}' duplicado no lote.")
        seen.add(item_norm.codigo)
        itens_normalizados.append(item_norm)

    norm_codes = [it.codigo for it in itens_normalizados]

    # 5) Checagem de duplicidade / upgrade de QR no banco
    from qr_payload_utils import (
        MSG_QR_ALERTA_ML,
        apply_qr_payload_if_needed,
        needs_qr_update,
        should_store_qr_payload_raw,
    )

    existing_rows = list(
        db.scalars(
            select(Saida).where(
                Saida.sub_base == sub_base,
                Saida.codigo.in_(norm_codes),
            )
        ).all()
    )
    existing_by_codigo = {str(s.codigo): s for s in existing_rows}

    from hub_ownership import checar_propriedade_bipagem, raise_pacote_indisponivel

    for it in itens_normalizados:
        bloqueio_hub = checar_propriedade_bipagem(
            db,
            sub_base=sub_base,
            codigo=it.codigo,
            qr_payload_raw=getattr(it, "qr_payload_raw", None),
            saida_local=existing_by_codigo.get(it.codigo),
        )
        if bloqueio_hub is not None:
            raise_pacote_indisponivel()

    from hub_copia import STATUS_RECEBIDO_TRANSPORTADORA, garantir_copia_leitura

    for it in itens_normalizados:
        if it.codigo in existing_by_codigo:
            continue
        copiada = garantir_copia_leitura(
            db,
            sub_base=sub_base,
            codigo=it.codigo,
            saida_local=None,
            status_inicial=STATUS_RECEBIDO_TRANSPORTADORA,
            username=getattr(current_user, "username", None),
            user_id=getattr(current_user, "id", None),
            qr_payload_raw=getattr(it, "qr_payload_raw", None),
            base=payload.base,
        )
        if copiada is not None:
            existing_by_codigo[str(copiada.codigo)] = copiada
            if str(copiada.codigo) != it.codigo:
                existing_by_codigo[it.codigo] = copiada

    items_by_codigo = {it.codigo: it for it in itens_normalizados}

    codigos_qr_atualizados: List[str] = []
    qr_alerta_lote = False

    # Upgrades de QR em códigos já existentes (sem nova cobrança/coleta)
    for codigo_existente, saida_existente in existing_by_codigo.items():
        item = items_by_codigo.get(codigo_existente)
        if item is None:
            continue
        qr_raw = getattr(item, "qr_payload_raw", None)
        serv_label = _servico_label_for_saida(_normalize_servico(item.servico))
        if needs_qr_update(saida_existente, qr_raw, serv_label):
            apply_qr_payload_if_needed(saida_existente, qr_raw, serv_label)
            codigos_qr_atualizados.append(codigo_existente)
        else:
            qr_flags = apply_qr_payload_if_needed(saida_existente, qr_raw, serv_label)
            if qr_flags.get("alerta"):
                qr_alerta_lote = True

    # Códigos que ainda seriam "duplicados" (existem e não precisavam de upgrade)
    # ETIQUETADO (envio próprio local) deve ser adotado na coleta, não tratado como duplicata.
    etiquetados_adotar: List[Saida] = []
    for c, s in existing_by_codigo.items():
        st = (s.status or "").strip().upper()
        if st == "ETIQUETADO" and c not in codigos_qr_atualizados:
            etiquetados_adotar.append(s)

    # Pedido sincronizado (ML/Shopee) aguardando coleta também é adotado — só na base do seller dono,
    # para não cobrar o seller errado.
    from pedido_sincronizado import aguardando_coleta

    base_coleta_key = payload.base.strip().upper()
    for c, s in existing_by_codigo.items():
        recebido = (s.status or "").strip().upper() == "RECEBIDO_TRANSPORTADORA"
        if not aguardando_coleta(s.status) and not recebido:
            continue
        if recebido:
            etiquetados_adotar.append(s)
            continue
        if (s.base or "").strip().upper() != base_coleta_key:
            raise HTTPException(
                409,
                f'O pedido {c} é do seller "{(s.base or "").strip() or "-"}". Colete-o na base desse seller.',
            )
        etiquetados_adotar.append(s)

    etiquetado_codigos = {str(s.codigo) for s in etiquetados_adotar}
    for c, s in existing_by_codigo.items():
        if s in etiquetados_adotar:
            etiquetado_codigos.add(c)
    cancelados = sorted(
        c
        for c, s in existing_by_codigo.items()
        if (s.status or "").strip().lower() == "cancelado"
    )
    if cancelados:
        raise HTTPException(
            409,
            f"Etiqueta cancelada. O código '{cancelados[0]}' não pode ser coletado.",
        )

    truly_dup = sorted(
        c
        for c in existing_by_codigo.keys()
        if c not in codigos_qr_atualizados and c not in etiquetado_codigos
    )

    # Apenas upgrades (nenhum código novo no lote)
    novos_itens = [
        it
        for it in itens_normalizados
        if it.codigo not in existing_by_codigo or it.codigo in etiquetado_codigos
    ]

    def _raise_ja_coletado(codigo_dup: str) -> None:
        saida_dup = existing_by_codigo.get(codigo_dup)
        base_origem = (getattr(saida_dup, "base", None) or "").strip() if saida_dup else ""
        base_destino = (payload.base or "").strip()
        origem_key = base_origem.upper()
        destino_key = base_destino.upper()
        if (
            saida_dup is not None
            and origem_key
            and destino_key
            and origem_key != destino_key
        ):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "COLETADO_OUTRA_BASE",
                    "codigo": codigo_dup,
                    "id_saida": int(saida_dup.id_saida),
                    "base_origem": base_origem,
                    "base_destino": base_destino,
                    "message": (
                        f"Já coletado para {base_origem}. "
                        f"Deseja transferir para {base_destino}?"
                    ),
                },
            )
        raise HTTPException(
            status_code=409,
            detail={
                "code": "JA_COLETADO",
                "codigo": codigo_dup,
                "id_saida": int(saida_dup.id_saida) if saida_dup is not None else None,
                "base_origem": base_origem or base_destino,
                "base_destino": base_destino,
                "message": f"Código '{codigo_dup}' já coletado.",
            },
        )

    if truly_dup and not novos_itens and not codigos_qr_atualizados:
        _raise_ja_coletado(truly_dup[0])

    if truly_dup and novos_itens:
        _raise_ja_coletado(truly_dup[0])

    if not novos_itens and codigos_qr_atualizados:
        totais = obter_totais_por_nome_base(
            db,
            sub_base=sub_base,
            base_nome=payload.base,
            data_operacao=data_operacao,
        )
        out_qr = LoteResponse(
            coleta=None,
            resumo=ResumoLote(
                inseridos=0,
                duplicados=0,
                codigos_duplicados=[],
                contagem={"shopee": 0, "mercado_livre": 0, "avulso": 0},
                precos={
                    "shopee": _fmt_money(p_shopee),
                    "ml": _fmt_money(p_ml),
                    "avulso": _fmt_money(p_avulso),
                },
                total=_fmt_money(Decimal("0.00")),
            ),
            saidas_criadas=[],
            totais=TotaisColetaBase(**totais),
            qr_atualizado=True,
            qr_alerta=qr_alerta_lote,
            qr_alerta_mensagem=MSG_QR_ALERTA_ML if qr_alerta_lote else None,
            codigos_qr_atualizados=codigos_qr_atualizados,
        )
        if client_action_id:
            completar_client_action(
                db,
                sub_base=sub_base,
                client_action_id=client_action_id,
                resultado=out_qr.model_dump(mode="json"),
                base=payload.base,
                codigo=norm_codes[0] if norm_codes else None,
            )
        try:
            db.commit()
        except Exception as e:
            db.rollback()
            raise HTTPException(500, f"Falha ao atualizar QR da coleta: {e}")
        return out_qr

    created = 0
    count = {"shopee": 0, "mercado_livre": 0, "avulso": 0}
    saidas_criadas: List[SaidaCriadaLote] = []
    coleta_ts = _timestamp_na_data(data_operacao)

    try:
        coleta = Coleta(
            sub_base=sub_base,
            base=payload.base,
            username_entregador=username_entregador,
            shopee=0,
            mercado_livre=0,
            avulso=0,
            valor_total=Decimal("0.00"),
            timestamp=coleta_ts,
        )
        db.add(coleta)
        db.flush()

        # 6) Inserção em loop, sem SELECTs dentro (somente códigos novos)
        from envio_proprio_service import admitir_envio_proprio_no_tenant, is_codigo_rte

        for item in novos_itens:
            serv_key = _normalize_servico(item.servico)
            codigo = item.codigo.strip()
            qr_raw = getattr(item, "qr_payload_raw", None)
            store_qr = should_store_qr_payload_raw(_servico_label_for_saida(serv_key), qr_raw)

            # Adota ETIQUETADO local (mesmo tenant gerador) ou pedido sincronizado aguardando coleta
            saida_existente = existing_by_codigo.get(codigo)
            sincronizado = saida_existente is not None and aguardando_coleta(saida_existente.status)
            recebido = saida_existente is not None and (
                (saida_existente.status or "").strip().upper() == "RECEBIDO_TRANSPORTADORA"
            )
            if saida_existente is not None and (
                sincronizado
                or recebido
                or (saida_existente.status or "").strip().upper() == "ETIQUETADO"
            ):
                status_anterior = (
                    "aguardando_coleta"
                    if sincronizado
                    else "RECEBIDO_TRANSPORTADORA"
                    if recebido
                    else "ETIQUETADO"
                )
                if sincronizado:
                    serv_key = _normalize_servico(saida_existente.servico)
                    detail = db.scalar(
                        select(SaidaDetail)
                        .where(SaidaDetail.id_saida == saida_existente.id_saida)
                        .order_by(SaidaDetail.id_detail.desc())
                        .limit(1)
                    )
                    if detail is not None:
                        detail.status = "Coletado"
                saida_existente.status = "coletado"
                saida_existente.base = payload.base
                saida_existente.id_coleta = coleta.id_coleta
                saida_existente.entregador = entregador_nome
                saida_existente.entregador_id = entregador_id
                saida_existente.data = data_operacao
                if getattr(item, "is_grande", False):
                    saida_existente.is_grande = True
                    if saida_existente.categoria_g_id is None:
                        saida_existente.categoria_g_id = garantir_categoria_padrao(db, sub_base).id
                db.add(
                    SaidaHistorico(
                        id_saida=saida_existente.id_saida,
                        evento="criado_coleta",
                        status_anterior=status_anterior,
                        status_novo="coletado",
                        user_id=getattr(current_user, "id", None),
                    )
                )
                db.add(
                    OwnerCobrancaItem(
                        sub_base=sub_base,
                        id_coleta=coleta.id_coleta,
                        id_saida=saida_existente.id_saida,
                        valor=valor_cobranca_owner,
                    )
                )
                count[serv_key] += 1
                created += 1
                saidas_criadas.append(SaidaCriadaLote(codigo=codigo, id_saida=saida_existente.id_saida))
                continue

            # RTE de outro Owner / snapshot global → materializa Saida Avulso local
            if is_codigo_rte(codigo) and codigo not in existing_by_codigo:
                admitida = admitir_envio_proprio_no_tenant(
                    db,
                    sub_base=sub_base,
                    codigo=codigo,
                    status_inicial="coletado",
                    username=getattr(current_user, "username", None),
                    base=payload.base,
                    user_id=getattr(current_user, "id", None),
                    evento_historico="criado_coleta",
                )
                if admitida is not None:
                    admitida.id_coleta = coleta.id_coleta
                    admitida.entregador = entregador_nome
                    admitida.entregador_id = entregador_id
                    admitida.base = payload.base
                    admitida.data = data_operacao
                    if getattr(item, "is_grande", False):
                        admitida.is_grande = True
                        admitida.categoria_g_id = garantir_categoria_padrao(db, sub_base).id
                    db.add(
                        OwnerCobrancaItem(
                            sub_base=sub_base,
                            id_coleta=coleta.id_coleta,
                            id_saida=admitida.id_saida,
                            valor=valor_cobranca_owner,
                        )
                    )
                    count["avulso"] += 1
                    created += 1
                    saidas_criadas.append(SaidaCriadaLote(codigo=codigo, id_saida=admitida.id_saida))
                    continue

            saida = Saida(
                sub_base=sub_base,
                base=payload.base,
                username=getattr(current_user, "username", None),
                entregador=entregador_nome,
                entregador_id=entregador_id,
                codigo=codigo,
                servico=_servico_label_for_saida(serv_key),
                status="coletado",
                id_coleta=coleta.id_coleta,
                qr_payload_raw=qr_raw.strip() if store_qr and qr_raw else None,
                is_grande=getattr(item, "is_grande", False),
                categoria_g_id=(
                    garantir_categoria_padrao(db, sub_base).id
                    if getattr(item, "is_grande", False)
                    else None
                ),
                data=data_operacao,
            )
            db.add(saida)
            db.flush()
            qr_flags = apply_qr_payload_if_needed(saida, None, saida.servico)
            if qr_flags.get("alerta"):
                qr_alerta_lote = True
            db.add(
                SaidaHistorico(
                    id_saida=saida.id_saida,
                    evento="criado_coleta",
                    status_novo="coletado",
                    user_id=getattr(current_user, "id", None),
                )
            )

            # Cobrança do admin ao owner: somente Owner.valor por pacote (nunca BasePreco)
            db.add(
                OwnerCobrancaItem(
                    sub_base=sub_base,
                    id_coleta=coleta.id_coleta,
                    id_saida=saida.id_saida,
                    valor=valor_cobranca_owner,
                )
            )

            count[serv_key] += 1
            created += 1
            saidas_criadas.append(SaidaCriadaLote(codigo=codigo, id_saida=saida.id_saida))

        coleta.shopee = count["shopee"]
        coleta.mercado_livre = count["mercado_livre"]
        coleta.avulso = count["avulso"]
        coleta.valor_total = (
            count["shopee"] * p_shopee +
            count["mercado_livre"] * p_ml +
            count["avulso"] * p_avulso
        ).quantize(Decimal("0.01"))

        agregar_leitura(
            db,
            current_user=current_user,
            coleta=coleta,
            base_nome=payload.base,
            data_operacao=data_operacao,
        )

        totais = obter_totais_por_nome_base(
            db,
            sub_base=sub_base,
            base_nome=payload.base,
            data_operacao=data_operacao,
        )
        out = LoteResponse(
            coleta=ColetaOut.model_validate(coleta),
            resumo=ResumoLote(
                inseridos=created,
                duplicados=0,
                codigos_duplicados=[],
                contagem=count,
                precos={
                    "shopee": _fmt_money(p_shopee),
                    "ml": _fmt_money(p_ml),
                    "avulso": _fmt_money(p_avulso),
                },
                total=_fmt_money(coleta.valor_total),
            ),
            saidas_criadas=saidas_criadas,
            totais=TotaisColetaBase(**totais),
            qr_atualizado=bool(codigos_qr_atualizados),
            qr_alerta=qr_alerta_lote,
            qr_alerta_mensagem=MSG_QR_ALERTA_ML if qr_alerta_lote else None,
            codigos_qr_atualizados=codigos_qr_atualizados,
        )
        if client_action_id:
            completar_client_action(
                db,
                sub_base=sub_base,
                client_action_id=client_action_id,
                resultado=out.model_dump(mode="json"),
                base=payload.base,
                codigo=saidas_criadas[0].codigo if saidas_criadas else (norm_codes[0] if norm_codes else None),
                id_saida=saidas_criadas[0].id_saida if saidas_criadas else None,
                id_coleta=coleta.id_coleta,
                id_execucao=getattr(coleta, "execucao_id", None),
            )

        db.commit()
        db.refresh(coleta)
        return out

    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(500, f"Falha ao registrar lote: {e}")


# ============================================================
# Importação por planilha (CSV/XLSX) — preview → confirmar → geocode
# ============================================================

@router.post("/import/preview", status_code=202)
async def preview_import_coletas(
    base: str = Query(..., min_length=1),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Inicia análise assíncrona do CSV/XLSX. Poll em GET /import/preview/{job_id}."""
    from coleta_import_preview_jobs import create_preview_job
    from coleta_import_service import read_upload

    sub_base = _sub_base_from_token_or_422(current_user)
    exigir_modo(db, sub_base, "codigo")
    content, filename = await read_upload(file)
    base_nome = base.strip()
    user_id = int(getattr(current_user, "id", 0) or 0)
    if not user_id:
        raise HTTPException(401, "Usuário inválido.")
    job_id = create_preview_job(
        user_id=user_id,
        sub_base=sub_base,
        base_nome=base_nome,
        content=content,
        filename=filename,
    )
    return {"job_id": job_id}


@router.get("/import/preview/{job_id}")
def preview_import_coletas_status(
    job_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Progresso e resultado do preview assíncrono."""
    from coleta_import_preview_jobs import snapshot_preview_job

    sub_base = _sub_base_from_token_or_422(current_user)
    # Garante mesmo modo da tela de coleta.
    exigir_modo(db, sub_base, "codigo")
    user_id = int(getattr(current_user, "id", 0) or 0)
    snap = snapshot_preview_job(job_id=job_id, user_id=user_id, sub_base=sub_base)
    if not snap:
        raise HTTPException(404, "Análise não encontrada ou expirada. Analise novamente.")
    return snap


@router.post("/import/confirmar", status_code=202)
def confirmar_import_coletas(
    payload: ColetaImportConfirmIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Inicia gravação assíncrona. Poll em GET /import/confirmar/{job_id}."""
    from coleta_import_confirm_jobs import create_confirm_job

    sub_base = _sub_base_from_token_or_422(current_user)
    exigir_modo(db, sub_base, "codigo")
    data_operacao = _resolver_data_operacao_leitura(current_user, payload.data_operacao)
    if data_operacao < hoje_operacao():
        from coleta_operacional_routes import _garantir_nao_fechado
        from coleta_operacional_service import resolver_executor as _resolver_executor_op

        _, motoboy_id_chk = _resolver_executor_op(db, current_user)
        _garantir_nao_fechado(
            db,
            sub_base=sub_base,
            base_nome=payload.base.strip(),
            data_operacao=data_operacao,
            motoboy_id=motoboy_id_chk,
        )
    user_id = int(getattr(current_user, "id", 0) or 0)
    if not user_id:
        raise HTTPException(401, "Usuário inválido.")
    job_id = create_confirm_job(
        user_id=user_id,
        sub_base=sub_base,
        base_nome=payload.base.strip(),
        data_operacao=data_operacao,
        linhas=list(payload.linhas or []),
    )
    return {"job_id": job_id}


@router.get("/import/confirmar/{job_id}")
def confirmar_import_coletas_status(
    job_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Progresso e resultado da confirmação assíncrona."""
    from coleta_import_confirm_jobs import snapshot_confirm_job

    sub_base = _sub_base_from_token_or_422(current_user)
    exigir_modo(db, sub_base, "codigo")
    user_id = int(getattr(current_user, "id", 0) or 0)
    snap = snapshot_confirm_job(job_id=job_id, user_id=user_id, sub_base=sub_base)
    if not snap:
        raise HTTPException(404, "Confirmação não encontrada ou expirada. Tente novamente.")
    return snap


@router.post("/import/geocode")
def geocode_import_coletas(
    payload: ColetaImportGeocodeIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Localiza no mapa um lote de pacotes importados (progresso na UI)."""
    from coleta_import_service import geocode_saidas_lote

    sub_base = _sub_base_from_token_or_422(current_user)
    return geocode_saidas_lote(db, sub_base=sub_base, id_saidas=payload.id_saidas)


@router.post("/lancar-avulso", response_model=ColetaLancarAvulsoOut, status_code=201)
def lancar_avulso_coleta(
    payload: ColetaLancarAvulsoIn,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    x_client_action_id: Optional[str] = Header(None, alias="X-Client-Action-Id"),
):
    """Cria pacotes avulsos já coletados e vinculados à mesma coleta."""
    from saidas_routes import _PENDING_AVULSO_KEY_RE
    from upload_storage_utils import MAX_FOTOS_POR_EVENTO_TENTATIVA, build_foto_item, serialize_foto_items

    sub_base = _sub_base_from_token_or_422(current_user)
    role_raw = getattr(current_user, "role", None)
    try:
        role = int(role_raw) if role_raw is not None else -1
    except (TypeError, ValueError):
        role = -1
    if role not in (0, 1, 2, 3, 4):
        raise HTTPException(status_code=403, detail="Acesso restrito à operação.")
    if bool(getattr(current_user, "ignorar_coleta", False)):
        raise HTTPException(status_code=403, detail="Fluxo de coletas desativado para este owner.")

    ensure_lancar_avulso_allowed(db, current_user, contexto="coleta")
    base = payload.base.strip()
    if not base:
        raise HTTPException(status_code=422, detail="Informe a base para registrar a coleta.")
    base = _nome_canonico_base(db, sub_base, base)
    payload.base = base

    # PRD-020.1: replay idempotente no sync offline (foto + lançamento).
    client_action_id = norm_client_action_id(x_client_action_id)
    claim, replay = claim_client_action(
        db,
        sub_base=sub_base,
        client_action_id=client_action_id,
        base=base,
    )
    if claim == "replay" and replay is not None:
        response.status_code = 200
        return ColetaLancarAvulsoOut.model_validate(replay)
    if claim == "in_progress":
        raise HTTPException(
            409,
            detail={
                "code": "COLETA_AVULSO_EM_ANDAMENTO",
                "message": "Este avulso ainda está sendo processado. Aguarde e tente de novo.",
            },
        )

    # Obrigação: política global do owner e/ou flag do motoboy da sessão.
    motoboy = None
    if role == 4:
        motoboy_id = getattr(current_user, "motoboy_id", None)
        motoboy = db.get(Motoboy, int(motoboy_id)) if motoboy_id else None
    from leitura_manual_auth import resolve_avulso_exige_foto

    avulso_exige_foto = resolve_avulso_exige_foto(db, sub_base=sub_base, motoboy=motoboy)

    foto_keys: List[str] = []
    for k in list(payload.foto_object_keys or []):
        kk = (k or "").strip()
        if kk and kk not in foto_keys:
            foto_keys.append(kk)
    single_key = (payload.foto_object_key or "").strip() or None
    if single_key and single_key not in foto_keys:
        foto_keys.insert(0, single_key)
    foto_keys = foto_keys[:MAX_FOTOS_POR_EVENTO_TENTATIVA]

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

    label_norm = _normalizar_label_avulso(payload.identificacao)
    from avulso_campos_service import (
        build_label_amigavel,
        create_lote,
        persist_valores_para_saidas,
        resolve_campos_ativos,
        validate_campos_payload,
    )

    campos_cfg = resolve_campos_ativos(db, sub_base=sub_base, contexto="COLETA_AVULSO")
    valores_norm = validate_campos_payload(
        campos_cfg,
        payload.campos,
        identificacao_legado=payload.identificacao,
    )

    codigos = [
        _gerar_codigo_avulso(db, label_norm)
        for _ in range(int(payload.quantidade))
    ]
    lote_row = create_lote(
        db,
        sub_base=sub_base,
        origem="coleta",
        quantidade=len(codigos),
        criado_por=getattr(current_user, "id", None),
    )
    # Chamada interna (não via FastAPI Depends): repassar Response e
    # x_client_action_id=None — o default Header(...) não é str.
    lote = registrar_coleta_em_lote(
        ColetaLoteIn(
            base=base,
            itens=[ItemLote(codigo=codigo, servico="Avulso") for codigo in codigos],
            data_operacao=payload.data_operacao,
        ),
        response=response,
        db=db,
        current_user=current_user,
        x_client_action_id=None,
    )

    if lote.coleta is None:
        raise HTTPException(500, "Falha ao registrar avulso na coleta.")

    id_saidas = [int(item.id_saida) for item in lote.saidas_criadas]
    try:
        for item in lote.saidas_criadas:
            saida = db.get(Saida, item.id_saida)
            if saida:
                saida.avulso_lote_id = int(lote_row.id)
                if payload.identificacao and not saida.base:
                    saida.base = (payload.identificacao or "").strip() or saida.base
                db.add(saida)
        persist_valores_para_saidas(
            db,
            id_saidas=id_saidas,
            campos_cfg=campos_cfg,
            valores_norm=valores_norm,
        )
        db.commit()
    except Exception:
        db.rollback()
        # saidas já criadas; não falha o fluxo principal

    if foto_keys:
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
        try:
            for item in lote.saidas_criadas:
                db.add(
                    SaidaDetail(
                        id_saida=item.id_saida,
                        id_entregador=int(getattr(current_user, "motoboy_id", None) or 0),
                        status="coletado",
                        tentativa=1,
                        foto_url=foto_payload,
                    )
                )
            db.commit()
        except Exception:
            db.rollback()
            raise HTTPException(500, "Avulso criado, mas falhou ao vincular a foto.")

    ids_por_codigo = {item.codigo: item.id_saida for item in lote.saidas_criadas}
    labels = [
        build_label_amigavel(
            codigo,
            base_legado=payload.identificacao,
            campos_cfg=campos_cfg,
            valores=valores_norm,
        )
        for codigo in codigos
    ]
    saidas = [
        ColetaAvulsoSaidaOut(
            id_saida=ids_por_codigo[codigo],
            codigo=codigo,
            servico="Avulso",
            status="coletado",
        )
        for codigo in codigos
    ]
    quantidade = len(saidas)
    mensagem = (
        "1 avulso registrado na coleta."
        if quantidade == 1
        else f"{quantidade} avulsos registrados na coleta."
    )
    out = ColetaLancarAvulsoOut(
        quantidade_criada=quantidade,
        codigos=codigos,
        saidas=saidas,
        coleta=lote.coleta,
        mensagem=mensagem,
        totais=lote.totais,
        lote_id=int(lote_row.id),
        labels=labels,
    )
    if client_action_id:
        completar_client_action(
            db,
            sub_base=sub_base,
            client_action_id=client_action_id,
            resultado=out.model_dump(mode="json"),
            base=base,
            codigo=codigos[0] if codigos else None,
            id_saida=saidas[0].id_saida if saidas else None,
            id_coleta=int(lote.coleta.id_coleta) if lote.coleta else None,
        )
        try:
            db.commit()
        except Exception:
            db.rollback()
    return out


# ============================================================
# POST /coletas/manual — endpoint legado; respeita manual/ambos e a chave ignorar_coleta
# ============================================================

def _require_coleta_manual_permitida(db: Session, sub_base: str) -> None:
    """Mantém o endpoint legado, mas respeita a exclusividade configurada pelo owner."""
    exigir_modo(db, sub_base, "coleta_manual")


@router.post("/manual", response_model=ColetaOut, status_code=201)
def criar_coleta_manual(
    payload: ColetaManualCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    sub_base = _sub_base_from_token_or_422(current_user)
    _require_coleta_manual_permitida(db, sub_base)
    role_raw = getattr(current_user, "role", -1)
    role = int(role_raw) if role_raw is not None else -1
    if role not in (0, 1, 2) and payload.data != hoje_operacao():
        raise HTTPException(403, "O usuário pode lançar coleta somente no dia atual.")

    base_norm = _nome_canonico_base(db, sub_base, payload.base.strip())
    payload.base = base_norm
    # Impedir duplicata: um único lançamento manual por (data, base) na mesma sub_base
    dt_day = datetime.datetime.combine(payload.data, datetime.time.min)
    dt_next = dt_day + timedelta(days=1)
    existente = db.scalar(
        select(Coleta).where(
            Coleta.sub_base == sub_base,
            func.upper(Coleta.base) == base_norm.upper(),
            Coleta.timestamp >= dt_day,
            Coleta.timestamp < dt_next,
            Coleta.origem == "manual",
        )
    )
    if existente:
        raise HTTPException(
            409,
            "Já existe um lançamento para essa mesma data e base. Use a opção Editar no registro existente.",
        )

    base_ref = resolver_base(db, sub_base, nome=base_norm)
    exigir_dia_programado(
        db,
        sub_base=sub_base,
        base=base_ref,
        data_operacao=payload.data,
    )

    p_shopee, p_ml, p_avulso = _get_precos_cached(db, sub_base, base_norm)

    valor_total = (
        _decimal(payload.shopee) * p_shopee
        + _decimal(payload.mercado_livre) * p_ml
        + _decimal(payload.avulso) * p_avulso
    ).quantize(Decimal("0.01"))

    username = getattr(current_user, "username", None) or "-"
    timestamp = datetime.datetime.combine(payload.data, datetime.time.min)

    pacotes_g_val = getattr(payload, "pacotes_g", 0) or 0
    g_shopee_val = getattr(payload, "g_shopee", 0) or 0
    g_ml_val = getattr(payload, "g_ml", 0) or 0
    g_avulso_val = getattr(payload, "g_avulso", 0) or 0
    g_mapa = None
    if payload.g_categorias:
        g_mapa, g_tot = normalizar_g_categorias(db, sub_base, [i.model_dump() for i in payload.g_categorias])
        g_shopee_val, g_ml_val, g_avulso_val = g_tot["shopee"], g_tot["ml"], g_tot["avulso"]
        pacotes_g_val = g_shopee_val + g_ml_val + g_avulso_val
    coleta = Coleta(
        sub_base=sub_base,
        base=base_norm,
        username_entregador=username,
        shopee=payload.shopee,
        mercado_livre=payload.mercado_livre,
        avulso=payload.avulso,
        valor_total=valor_total,
        origem="manual",
        timestamp=timestamp,
        pacotes_g=pacotes_g_val,
        g_shopee=g_shopee_val,
        g_ml=g_ml_val,
        g_avulso=g_avulso_val,
        g_categorias=g_mapa,
    )
    db.add(coleta)
    db.flush()
    executor, motoboy_id = resolver_executor(db, current_user)
    from coleta_operacional_routes import _garantir_nao_fechado
    _garantir_nao_fechado(
        db,
        sub_base=sub_base,
        base_nome=base_norm,
        data_operacao=payload.data,
        motoboy_id=motoboy_id,
    )
    execucao = obter_ou_criar_execucao(
        db,
        sub_base=sub_base,
        base=base_ref,
        data_operacao=payload.data,
        modo="coleta_manual",
    )
    total_manual = int(payload.shopee or 0) + int(payload.mercado_livre or 0) + int(payload.avulso or 0)
    if total_manual == 0:
        exigir_pode_marcar_sem_volume(
            db,
            execucao=execucao,
            base_nome=base_norm,
            sub_base=sub_base,
            data_operacao=payload.data,
        )
    participante = db.scalar(
        select(ColetaExecucaoParticipante).where(
            ColetaExecucaoParticipante.execucao_id == execucao.id_execucao,
            ColetaExecucaoParticipante.user_id == executor.id,
        )
    )
    if participante and getattr(participante, "status", "finalizado") != "em_coleta":
        raise HTTPException(409, "Este usuário já lançou a coleta nesta base.")
    participante = participante or ColetaExecucaoParticipante(
        execucao_id=execucao.id_execucao,
        sub_base=sub_base,
        user_id=executor.id,
        motoboy_id=motoboy_id,
        username=executor.username,
        atualizado_por_user_id=current_user.id,
    )
    participante.shopee = payload.shopee
    participante.mercado_livre = payload.mercado_livre
    participante.avulso = payload.avulso
    participante.pacotes_g = pacotes_g_val
    participante.g_shopee = g_shopee_val
    participante.g_ml = g_ml_val
    participante.g_avulso = g_avulso_val
    participante.g_categorias = g_mapa
    participante.sem_volume = total_manual == 0
    participante.status = "finalizado"
    participante.atualizado_em = datetime.datetime.now()
    participante.atualizado_por_user_id = current_user.id
    if participante.id_participante is None:
        db.add(participante)
    db.flush()
    coleta.execucao_id = execucao.id_execucao
    coleta.participante_id = participante.id_participante
    atualizar_status_execucao(execucao)
    db.commit()
    db.refresh(coleta)

    return ColetaOut.model_validate(coleta)


# ============================================================
# PATCH /coletas/manual/{id_coleta}
# ============================================================

@router.patch("/manual/{id_coleta}", response_model=ColetaOut)
def atualizar_coleta_manual(
    id_coleta: int,
    payload: ColetaManualUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    sub_base = _sub_base_from_token_or_422(current_user)
    _require_coleta_manual_permitida(db, sub_base)

    coleta = db.get(Coleta, id_coleta)
    if not coleta or coleta.sub_base != sub_base:
        raise HTTPException(404, "Coleta não encontrada.")

    origem = getattr(coleta, "origem", "codigo")
    if origem != "manual":
        raise HTTPException(403, "Só é possível editar coletas com origem 'manual'.")

    role_raw = getattr(current_user, "role", -1)
    role = int(role_raw) if role_raw is not None else -1
    participante_atual = db.get(ColetaExecucaoParticipante, coleta.participante_id) if coleta.participante_id else None
    if role not in (0, 1, 2):
        if not participante_atual or participante_atual.user_id != current_user.id:
            raise HTTPException(403, "Você só pode editar seu próprio lançamento.")
        if coleta.timestamp.date() != hoje_operacao():
            raise HTTPException(403, "O usuário pode editar somente a coleta do dia atual.")
    from coleta_operacional_routes import _garantir_nao_fechado
    _garantir_nao_fechado(
        db,
        sub_base=sub_base,
        base_nome=coleta.base,
        data_operacao=coleta.timestamp.date(),
        motoboy_id=participante_atual.motoboy_id if participante_atual else None,
    )

    if payload.shopee is not None:
        coleta.shopee = payload.shopee
    if payload.mercado_livre is not None:
        coleta.mercado_livre = payload.mercado_livre
    if payload.avulso is not None:
        coleta.avulso = payload.avulso
    if payload.pacotes_g is not None:
        coleta.pacotes_g = payload.pacotes_g
    if payload.g_shopee is not None:
        coleta.g_shopee = payload.g_shopee
    if payload.g_ml is not None:
        coleta.g_ml = payload.g_ml
    if payload.g_avulso is not None:
        coleta.g_avulso = payload.g_avulso
    novo_total = int(coleta.shopee or 0) + int(coleta.mercado_livre or 0) + int(coleta.avulso or 0)
    if novo_total == 0 and participante_atual and participante_atual.execucao:
        exigir_pode_marcar_sem_volume(
            db,
            execucao=participante_atual.execucao,
            base_nome=coleta.base,
            sub_base=sub_base,
            data_operacao=coleta.timestamp.date(),
        )

    if "g_categorias" in payload.model_fields_set:
        g_mapa, g_tot = normalizar_g_categorias(
            db, sub_base, [i.model_dump() for i in (payload.g_categorias or [])]
        )
        coleta.g_categorias = g_mapa
        coleta.g_shopee, coleta.g_ml, coleta.g_avulso = g_tot["shopee"], g_tot["ml"], g_tot["avulso"]
        coleta.pacotes_g = g_tot["shopee"] + g_tot["ml"] + g_tot["avulso"]
    elif any(v is not None for v in (payload.pacotes_g, payload.g_shopee, payload.g_ml, payload.g_avulso)):
        # Totais sem categoria: o fechamento atribui à categoria padrão.
        coleta.g_categorias = None

    participante = participante_atual
    if participante:
        for campo in ("shopee", "mercado_livre", "avulso", "pacotes_g", "g_shopee", "g_ml", "g_avulso"):
            setattr(participante, campo, getattr(coleta, campo) or 0)
        participante.g_categorias = coleta.g_categorias
        participante.sem_volume = novo_total == 0
        participante.status = "finalizado"
        participante.versao += 1
        participante.atualizado_em = datetime.datetime.now()
        participante.atualizado_por_user_id = current_user.id
        atualizar_status_execucao(participante.execucao)

    p_shopee, p_ml, p_avulso = _get_precos_cached(db, coleta.sub_base, coleta.base)
    coleta.valor_total = (
        _decimal(coleta.shopee) * p_shopee
        + _decimal(coleta.mercado_livre) * p_ml
        + _decimal(coleta.avulso) * p_avulso
    ).quantize(Decimal("0.01"))

    db.commit()
    db.refresh(coleta)

    return ColetaOut.model_validate(coleta)


# ============================================================
# GET /coletas
# (REFATORADO: sub_base vem do JWT; remove 2-3 SELECTs por request)
# ============================================================

@router.get("/", response_model=List[ColetaOut])
def list_coletas(
    base: Optional[str] = Query(None),
    username_entregador: Optional[str] = Query(None),
    data_inicio: Optional[datetime.date] = Query(None),
    data_fim: Optional[datetime.date] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    sub_base_user = _sub_base_from_token_or_422(current_user)

    stmt = select(Coleta).where(Coleta.sub_base == sub_base_user)

    if base:
        stmt = stmt.where(Coleta.base == base.strip())

    if username_entregador:
        stmt = stmt.where(Coleta.username_entregador == username_entregador.strip())

    if data_inicio:
        dt_start = datetime.datetime.combine(data_inicio, datetime.time.min)
        stmt = stmt.where(Coleta.timestamp >= dt_start)

    if data_fim:
        dt_end = datetime.datetime.combine(data_fim, datetime.time(23, 59, 59))
        stmt = stmt.where(Coleta.timestamp <= dt_end)

    stmt = stmt.where(
        (Coleta.shopee != 0) |
        (Coleta.mercado_livre != 0) |
        (Coleta.avulso != 0) |
        (Coleta.valor_total != 0)
    )

    stmt = stmt.order_by(Coleta.timestamp.desc())
    rows = db.scalars(stmt).all()
    return rows


# ============================================================
# POST /coletas/recalcular/{id_coleta}
# ============================================================

@router.post("/recalcular/{id_coleta}", response_model=ColetaOut)
def api_recalcular_coleta(id_coleta: int, db: Session = Depends(get_db)):
    coleta = recalcular_coleta(db, id_coleta)
    return ColetaOut.model_validate(coleta)


# ============================================================
# NOVA ROTA — /coletas/resumo
# Agrupamento POR DIA + BASE com paginação real
# (REFATORADO: sub_base vem do JWT; remove 2-3 SELECTs por request)
# ============================================================

class ResumoItem(BaseModel):
    data: str
    base: str
    shopee: int
    mercado_livre: int
    avulso: int
    valor_total: Decimal
    cancelados: int
    entregadores: str
    pacotes_g: int = 0
    id_coleta: Optional[int] = None
    origem: Optional[str] = None
    fechamento_status: Optional[str] = None
    id_fechamento: Optional[int] = None


class ResumoResponse(BaseModel):
    page: int
    pageSize: int
    totalPages: int
    totalItems: int
    items: List[ResumoItem]
    sumShopee: int
    sumMercado: int
    sumAvulso: int
    sumValor: Decimal
    sumCancelados: int
    sumTotalColetas: int
    contextoFechamento: Optional[Dict] = None  # { id_fechamento, status, base, periodo_inicio, periodo_fim } quando base+periodo definidos


@router.get("/resumo", response_model=ResumoResponse)
def resumo_coletas(
    base: Optional[str] = Query(None),
    data_inicio: Optional[datetime.date] = Query(None),
    data_fim: Optional[datetime.date] = Query(None),
    fechamento_status: Optional[str] = Query(None),  # PENDENTE | GERADO | REAJUSTADO | RECEBIDO
    page: int = Query(1, ge=1),
    pageSize: int = Query(200, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    sub_base_user = _sub_base_from_token_or_422(current_user)

    base_norm = base.strip().lower() if base else None

    dt_start = None
    dt_end = None
    if data_inicio:
        dt_start = datetime.datetime.combine(data_inicio, datetime.time.min)
    if data_fim:
        dt_end = datetime.datetime.combine(data_fim, datetime.time(23, 59, 59))

    # ----------------------------------------------------------
    # Filtro principal — tabela COLETAS
    # ----------------------------------------------------------
    stmt = select(Coleta).where(Coleta.sub_base == sub_base_user)

    if base_norm:
        stmt = stmt.where(func.lower(Coleta.base) == base_norm)

    if dt_start:
        stmt = stmt.where(Coleta.timestamp >= dt_start)

    if dt_end:
        stmt = stmt.where(Coleta.timestamp <= dt_end)

    stmt = stmt.order_by(Coleta.timestamp.asc())
    rows = db.scalars(stmt).all()

    # ----------------------------------------------------------
    # Buscar SAIDAS para cancelados e pacotes G
    # ----------------------------------------------------------
    base_saidas_stmt = select(Saida).where(Saida.sub_base == sub_base_user)

    if base_norm:
        base_saidas_stmt = base_saidas_stmt.where(func.lower(Saida.base) == base_norm)

    if data_inicio:
        base_saidas_stmt = base_saidas_stmt.where(Saida.data >= data_inicio)

    if data_fim:
        base_saidas_stmt = base_saidas_stmt.where(Saida.data <= data_fim)

    # Cancelados
    cancelados_rows = db.scalars(
        base_saidas_stmt.where(func.lower(Saida.status) == "cancelado")
    ).all()

    mapa_cancelados: Dict[str, int] = {}
    for c in cancelados_rows:
        dia = c.timestamp.date().isoformat()
        baseKey = (c.base or "").strip().upper()
        key = f"{dia}_{baseKey}"
        mapa_cancelados[key] = mapa_cancelados.get(key, 0) + 1

    # Pacotes G (Saida.is_grande == True)
    g_rows = db.scalars(
        base_saidas_stmt.where(Saida.is_grande.is_(True))
    ).all()
    mapa_g_saidas: Dict[str, int] = {}
    for s in g_rows:
        dia = s.timestamp.date().isoformat()
        baseKey = (s.base or "").strip().upper()
        key = f"{dia}_{baseKey}"
        mapa_g_saidas[key] = mapa_g_saidas.get(key, 0) + 1

    # ----------------------------------------------------------
    # Coletas manuais: uma linha por coleta (não agregar)
    # Coletas codigo: agrupar por DIA + BASE
    # ----------------------------------------------------------
    lista: List[ResumoItem] = []
    agrupado: Dict[str, Dict] = {}

    for r in rows:
        dia = r.timestamp.date().isoformat()
        baseKey = (r.base or "").strip().upper()
        key = f"{dia}_{baseKey}"
        origem = getattr(r, "origem", None) or "codigo"

        if origem == "manual":
            canc = mapa_cancelados.get(key, 0)
            lista.append(
                ResumoItem(
                    data=dia,
                    base=baseKey,
                    shopee=r.shopee,
                    mercado_livre=r.mercado_livre,
                    avulso=r.avulso,
                    valor_total=r.valor_total,
                    cancelados=canc,
                    entregadores=(r.username_entregador or "-"),
                    pacotes_g=getattr(r, "pacotes_g", 0) or 0,
                    id_coleta=r.id_coleta,
                    origem="manual",
                )
            )
        else:
            if key not in agrupado:
                agrupado[key] = {
                    "data": dia,
                    "base": baseKey,
                    "shopee": 0,
                    "mercado_livre": 0,
                    "avulso": 0,
                    "valor_total": Decimal("0.00"),
                    "entregadores": set(),
                    "pacotes_g": 0,
                }
            agrupado[key]["shopee"] += r.shopee
            agrupado[key]["mercado_livre"] += r.mercado_livre
            agrupado[key]["avulso"] += r.avulso
            agrupado[key]["valor_total"] += r.valor_total
            agrupado[key]["entregadores"].add(r.username_entregador or "-")
            agrupado[key]["pacotes_g"] += getattr(r, "pacotes_g", 0) or 0

    for key, item in agrupado.items():
        canc = mapa_cancelados.get(key, 0)
        lista.append(
            ResumoItem(
                data=item["data"],
                base=item["base"],
                shopee=item["shopee"],
                mercado_livre=item["mercado_livre"],
                avulso=item["avulso"],
                valor_total=item["valor_total"],
                cancelados=canc,
                entregadores=" | ".join(item["entregadores"]),
                pacotes_g=item.get("pacotes_g", 0),
                id_coleta=None,
                origem=None,
            )
        )

    lista.sort(key=lambda x: x.data)

    # ----------------------------------------------------------
    # Enriquecer com fechamento_status e id_fechamento
    # ----------------------------------------------------------
    flt_status = (fechamento_status or "").strip().upper() if fechamento_status else None
    if data_inicio and data_fim:
        fechamentos = db.scalars(
            select(BaseFechamento).where(
                BaseFechamento.sub_base == sub_base_user,
                BaseFechamento.periodo_fim >= data_inicio,
                BaseFechamento.periodo_inicio <= data_fim,
            )
        ).all()
        fech_por_key: Dict[tuple, BaseFechamento] = {}
        for f in fechamentos:
            base_f = (f.base or "").strip().upper()
            delta = (f.periodo_fim - f.periodo_inicio).days
            for d in range(delta + 1):
                dia = (f.periodo_inicio + timedelta(days=d)).isoformat()
                fech_por_key[(dia, base_f)] = f
        for item in lista:
            key = (item.data, item.base)
            fech = fech_por_key.get(key)
            if fech:
                st = (fech.status or "GERADO").upper()
                if st == "FECHADO":
                    st = "GERADO"
                item.fechamento_status = st
                item.id_fechamento = fech.id_fechamento
            else:
                item.fechamento_status = "PENDENTE"
                item.id_fechamento = None
    else:
        for item in lista:
            item.fechamento_status = "PENDENTE"
            item.id_fechamento = None

    # ----------------------------------------------------------
    # Somar pacotes G vindos de SAIDAS (is_grande)
    # ----------------------------------------------------------
    for item in lista:
        key_g = f"{item.data}_{item.base}"
        item.pacotes_g += mapa_g_saidas.get(key_g, 0)

    # Filtrar por fechamento_status se informado
    if flt_status:
        if flt_status == "PENDENTE":
            lista = [i for i in lista if (i.fechamento_status or "PENDENTE") == "PENDENTE"]
        else:
            lista = [i for i in lista if (i.fechamento_status or "").upper() == flt_status]

    # contextoFechamento: quando base + periodo definidos e há um único fechamento cobrindo
    contexto = None
    if base_norm and data_inicio and data_fim:
        base_upper = base_norm.upper() if base_norm else ""
        fech_unico = db.scalar(
            select(BaseFechamento).where(
                BaseFechamento.sub_base == sub_base_user,
                func.upper(BaseFechamento.base) == base_upper,
                BaseFechamento.periodo_inicio == data_inicio,
                BaseFechamento.periodo_fim == data_fim,
            )
        )
        if fech_unico:
            st = (fech_unico.status or "GERADO").upper()
            if st == "FECHADO":
                st = "GERADO"
            contexto = {
                "id_fechamento": fech_unico.id_fechamento,
                "status": st,
                "base": fech_unico.base,
                "periodo_inicio": fech_unico.periodo_inicio.isoformat(),
                "periodo_fim": fech_unico.periodo_fim.isoformat(),
            }

    sumShopee = sum(i.shopee for i in lista)
    sumMercado = sum(i.mercado_livre for i in lista)
    sumAvulso = sum(i.avulso for i in lista)
    sumValor = sum(i.valor_total for i in lista)
    sumCancelados = sum(i.cancelados for i in lista)
    sumTotalColetas = sumShopee + sumMercado + sumAvulso

    totalItems = len(lista)
    totalPages = (totalItems + pageSize - 1) // pageSize

    start = (page - 1) * pageSize
    end = start + pageSize
    items = lista[start:end]

    return ResumoResponse(
        page=page,
        pageSize=pageSize,
        totalPages=totalPages,
        totalItems=totalItems,
        items=items,
        sumShopee=sumShopee,
        sumMercado=sumMercado,
        sumAvulso=sumAvulso,
        sumValor=sumValor,
        sumCancelados=sumCancelados,
        sumTotalColetas=sumTotalColetas,
        contextoFechamento=contexto,
    )
