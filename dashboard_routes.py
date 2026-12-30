"""
Rotas do Dashboard Visão 360.
GET /dashboard/visao-360 — dados agregados para o dashboard (apenas ignorar_coleta=false).
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import select, func, or_
from sqlalchemy.orm import Session

from db import get_db
from auth import get_current_user
from base import _resolve_user_sub_base
from models import (
    BasePreco,
    Coleta,
    Entregador,
    Motoboy,
    Owner,
    Saida,
    SaidaHistorico,
    User,
)

from contabilidade_routes import _get_motoboy_nome as _contab_motoboy_nome, _resolve_actor_saida
from dashboard_admin_cobranca import (
    buscar_ids_entrada_periodo,
    carregar_cobranca_admin,
    detalhe_base_cobranca,
    receita_admin_owner,
    tipo_operacao_owner,
    valor_owner,
)
from entregador_routes import resolver_precos_entregador, resolver_precos_motoboy, _normalizar_servico
from entrada_na_base_utils import (
    contar_ainda_na_base_por_marketplace,
    contar_cancelados_apos_entrada_por_marketplace,
    detalhe_ainda_na_base_por_dia,
    listar_ainda_na_base,
    listar_cancelados_apos_entrada,
)
from acompanhamento_entradas_pure import volume_entrou_por_leitura
from acompanhamento_volume_service import (
    calcular_volume_que_entrou,
    pacotes_coletados_por_leitura_periodo,
)
from saida_prazo_entrega_pure import agregar_prazo, dia_civil_sp

router = APIRouter(prefix="/dashboard", tags=["Dashboard"])

OPERACAO_TZ = ZoneInfo("America/Sao_Paulo")

# Status considerados válidos (saiu/em rota/entregue/ausente — alinhado ao app mobile)
# Incluir "saiu_para_entrega" pois o app mobile grava SAIU_PARA_ENTREGA
STATUS_SAIDAS_VALIDOS = ["saiu", "saiu pra entrega", "saiu_pra_entrega", "saiu_para_entrega", "em_rota", "entregue", "ausente", "enviado_para_base"]
STATUS_CANCELADO = "cancelado"
STATUS_COLETADO = "coletado"

# Média histórica de entregas por rota (fallback quando não há histórico)
MEDIA_ENTREGAS_POR_ROTA_DEFAULT = 140


def _carregar_nomes_motoboy_ids(db: Session, motoboy_ids: List[int]) -> Dict[int, str]:
    from motoboy_nome_utils import carregar_nomes_motoboy_ids
    return carregar_nomes_motoboy_ids(db, motoboy_ids)


def _sub_base(user: User) -> str:
    sb = getattr(user, "sub_base", None)
    if not sb:
        raise HTTPException(422, "Usuário sem sub_base definida.")
    return sb


def _deve_exibir_saida(s: Saida) -> bool:
    """Regra: sem base + status saiu/coletado → não exibir. Só exibe sem base se status ≠ coletado e ≠ saiu."""
    base_ok = bool((s.base or "").strip())
    if base_ok:
        return True
    st = (s.status or "").lower().strip()
    if st in ("saiu", "saiu pra entrega", "saiu_pra_entrega", STATUS_COLETADO):
        return False
    return True


def _classify_servico(servico: Optional[str]) -> str:
    s = (servico or "").lower()
    if "shopee" in s:
        return "shopee"
    if "mercado" in s or "ml" in s or "flex" in s:
        return "mercado_livre"
    return "avulso"


def _saida_conta_para_indicador(saida: Saida, modo_entregas: str) -> bool:
    """Define elegibilidade de saída para indicadores conforme modo escolhido."""
    from saida_operacional_pure import status_aguardando_confirmacao_saida

    st = (getattr(saida, "status", None) or "").strip().lower()
    if status_aguardando_confirmacao_saida(st):
        return False
    if modo_entregas == "entregue":
        return st == "entregue"
    # modo "saiu"/"operacional" (default): status operacionais válidos
    return st in STATUS_SAIDAS_VALIDOS


def _owner_entrada_habilitada(db: Session, sub_base: str, user: User) -> bool:
    if bool(getattr(user, "entrada_obrigatoria_habilitada", False)):
        return True
    owner = db.scalar(select(Owner).where(Owner.sub_base == sub_base))
    return bool(owner and getattr(owner, "entrada_obrigatoria_habilitada", False))


def _bounds_periodo_operacional(data_inicio: date, data_fim: date) -> tuple[datetime, datetime]:
    """Intervalo [start, end) em horário de Brasília (naive), alinhado ao resumo de entradas."""
    start = datetime.combine(data_inicio, time.min, tzinfo=OPERACAO_TZ).replace(tzinfo=None)
    end = datetime.combine(data_fim + timedelta(days=1), time.min, tzinfo=OPERACAO_TZ).replace(tzinfo=None)
    return start, end


# --- Schemas de resposta ---


class StatusOperacionalOut(BaseModel):
    coletas_dia: int
    saidas_dia: int
    entregadores_ativos: int
    bases_ativas: int
    cancelamentos_dia: int


class CapacidadeOut(BaseModel):
    demanda: int
    capacidade_calculada: int
    saturacao_pct: float
    media_entregas_por_rota: float


class MarketplaceItemOut(BaseModel):
    nome: str
    coletas: int
    saidas: int
    taxa_aceitacao: float


class AceitacaoOut(BaseModel):
    taxa_aceitacao: float
    por_marketplace: List[MarketplaceItemOut]


class FifoBandOut(BaseModel):
    label: str
    count: int


class FifoPackageOut(BaseModel):
    id: str
    cliente_base: str
    codigo_pacote: str
    marketplace: str
    data_coleta: str
    dias_em_fila: int
    status: str


class FifoOut(BaseModel):
    bands: List[FifoBandOut]
    packages: List[FifoPackageOut]
    marketplaces: List[str]
    total_parados: int


class SlaEstimadoOut(BaseModel):
    taxa_aceitacao: float
    taxa_sucesso_historica: float
    sla_estimado_pct: float


class DailyEvolutionItemOut(BaseModel):
    date: str
    coletas: int
    saidas: int
    taxa_conversao: float


class RankingMotoboyOut(BaseModel):
    id: str
    nome: str
    entregas: int
    nivel: int
    dias_ativos: int
    taxa_sucesso: float


class RankingBaseOut(BaseModel):
    id: str
    nome: str
    coletas: int
    saidas: int
    shopee: int
    mercado_livre: int
    avulso: int


class Visao360Response(BaseModel):
    status_operacional: StatusOperacionalOut
    capacidade: CapacidadeOut
    aceitacao: AceitacaoOut
    gap_aceitacao: int
    fifo: FifoOut
    sla_estimado: SlaEstimadoOut
    daily_evolution: List[DailyEvolutionItemOut]
    ranking_motoboys: List[RankingMotoboyOut]
    ranking_bases: List[RankingBaseOut]


@router.get("/visao-360", response_model=Visao360Response)
def get_visao_360(
    request: Request,
    data_inicio: Optional[date] = Query(None),
    data_fim: Optional[date] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Retorna dados agregados para o dashboard Visão 360.
    Acesso: ignorar_coleta=false, role 0 ou 1.
    """
    ignorar_coleta = bool(getattr(request.state, "ignorar_coleta", True))
    role = int(getattr(current_user, "role", 99))
    if ignorar_coleta:
        raise HTTPException(
            status_code=403,
            detail="Dashboard Visão 360 disponível apenas para operações com coleta ativa.",
        )
    if role not in (0, 1):
        raise HTTPException(
            status_code=403,
            detail="Acesso restrito a administradores.",
        )

    sub_base = _sub_base(current_user)
    hoje = date.today()

    if data_inicio is None:
        data_inicio = hoje
    if data_fim is None:
        data_fim = hoje
    if data_inicio > data_fim:
        data_inicio, data_fim = data_fim, data_inicio

    dt_start = datetime.combine(data_inicio, time.min)
    dt_end = datetime.combine(data_fim, time(23, 59, 59))

    # Período extendido para evolução diária (últimos 7 dias) e taxa sucesso histórico (30 dias)
    periodo_7d_inicio = hoje - timedelta(days=6)
    periodo_30d_inicio = hoje - timedelta(days=29)

    # --- 1. COLETAS do período ---
    stmt_coletas = (
        select(Coleta)
        .where(Coleta.sub_base == sub_base)
        .where(Coleta.timestamp >= dt_start)
        .where(Coleta.timestamp <= dt_end)
        .where(
            (Coleta.shopee != 0)
            | (Coleta.mercado_livre != 0)
            | (Coleta.avulso != 0)
            | (Coleta.valor_total != 0)
        )
    )
    rows_coletas = db.execute(stmt_coletas).scalars().all()
    total_coletas = sum(
        (c.shopee or 0) + (c.mercado_livre or 0) + (c.avulso or 0) for c in rows_coletas
    )

    # --- 2. SAÍDAS do período (status válidos: saiu, entregue) — por dia civil ---
    stmt_saidas = (
        select(Saida)
        .where(Saida.sub_base == sub_base)
        .where(Saida.data >= data_inicio)
        .where(Saida.data <= data_fim)
        .where(Saida.codigo.isnot(None))
    )
    rows_saidas = db.execute(stmt_saidas).scalars().all()
    saidas_validas = [
        s for s in rows_saidas
        if (s.status or "").lower() in STATUS_SAIDAS_VALIDOS and _deve_exibir_saida(s)
    ]
    total_saidas = len(saidas_validas)
    cancelamentos = len([s for s in rows_saidas if (s.status or "").lower() == STATUS_CANCELADO])

    # --- 3. Entregadores ativos ---
    stmt_ent = select(Entregador).where(
        Entregador.sub_base == sub_base,
        Entregador.ativo == True,
    )
    rows_entregadores = db.execute(stmt_ent).scalars().all()
    entregadores_ativos = len(rows_entregadores)

    # --- 3b. Bases ativas (cadastro BasePreco ativo) ---
    sub_base_bases = _resolve_user_sub_base(db, current_user)
    stmt_bases = (
        select(BasePreco)
        .where(BasePreco.sub_base == sub_base_bases)
        .where(BasePreco.ativo.is_(True))
        .where(BasePreco.base.isnot(None))
    )
    rows_bases = db.scalars(stmt_bases).all()
    bases_ativas = len(
        {str(b.base).strip().upper() for b in rows_bases if b and b.base and str(b.base).strip()}
    )

    # --- 4. Aceitação por marketplace ---
    coletas_shopee = sum(c.shopee or 0 for c in rows_coletas)
    coletas_ml = sum(c.mercado_livre or 0 for c in rows_coletas)
    coletas_avulso = sum(c.avulso or 0 for c in rows_coletas)

    saidas_shopee = sum(1 for s in saidas_validas if _classify_servico(s.servico) == "shopee")
    saidas_ml = sum(1 for s in saidas_validas if _classify_servico(s.servico) == "mercado_livre")
    saidas_avulso = sum(1 for s in saidas_validas if _classify_servico(s.servico) == "avulso")

    def _taxa(c: int, s: int) -> float:
        return round((s / c * 100), 1) if c > 0 else 0.0

    por_marketplace = [
        MarketplaceItemOut(
            nome="Shopee",
            coletas=coletas_shopee,
            saidas=saidas_shopee,
            taxa_aceitacao=_taxa(coletas_shopee, saidas_shopee),
        ),
        MarketplaceItemOut(
            nome="Mercado Livre",
            coletas=coletas_ml,
            saidas=saidas_ml,
            taxa_aceitacao=_taxa(coletas_ml, saidas_ml),
        ),
        MarketplaceItemOut(
            nome="Avulso",
            coletas=coletas_avulso,
            saidas=saidas_avulso,
            taxa_aceitacao=_taxa(coletas_avulso, saidas_avulso),
        ),
    ]
    taxa_aceitacao = _taxa(total_coletas, total_saidas)

    # --- 5. Capacidade ---
    media_rota = MEDIA_ENTREGAS_POR_ROTA_DEFAULT
    capacidade = entregadores_ativos * int(media_rota) if entregadores_ativos else 0
    saturacao = round((total_coletas / capacidade * 100), 1) if capacidade > 0 else 0.0

    # --- 6. Taxa sucesso histórico (últimos 30 dias) ---
    stmt_30d = (
        select(Saida)
        .where(Saida.sub_base == sub_base)
        .where(Saida.timestamp >= datetime.combine(periodo_30d_inicio, time.min))
        .where(Saida.timestamp <= datetime.combine(hoje, time.max))
        .where(Saida.codigo.isnot(None))
    )
    rows_30d = db.execute(stmt_30d).scalars().all()
    saidas_30d_validas = [
        s for s in rows_30d
        if (s.status or "").lower() in STATUS_SAIDAS_VALIDOS and _deve_exibir_saida(s)
    ]
    entregues_30d = len([s for s in saidas_30d_validas if (s.status or "").lower() == "entregue"])
    taxa_sucesso_historica = (
        round((entregues_30d / len(saidas_30d_validas) * 100), 1)
        if saidas_30d_validas
        else 99.0
    )

    # SLA estimado: média ponderada aceitação + sucesso (simplificado)
    sla_estimado_pct = round((taxa_aceitacao * 0.5 + taxa_sucesso_historica * 0.5), 1)

    # --- 7. FIFO: pacotes com status coletado ---
    stmt_fifo = (
        select(Saida)
        .where(Saida.sub_base == sub_base)
        .where(func.lower(Saida.status) == STATUS_COLETADO)
        .where(Saida.codigo.isnot(None))
    )
    rows_fifo = db.execute(stmt_fifo).scalars().all()
    hoje_date = date.today()
    bands = [{"label": "D-1", "count": 0}, {"label": "D-2", "count": 0}, {"label": "D-3", "count": 0}, {"label": "≥ D-4", "count": 0}]
    packages: List[Dict[str, Any]] = []
    marketplaces_set: set = set()

    for s in rows_fifo:
        if not _deve_exibir_saida(s):
            continue
        d = (s.timestamp or getattr(s, "data", None)) or s.timestamp
        if hasattr(d, "date"):
            d = d.date()
        elif isinstance(d, datetime):
            d = d.date()
        else:
            d = hoje_date
        dias = (hoje_date - d).days
        if dias < 0:
            dias = 0

        t = _classify_servico(s.servico)
        if t == "shopee":
            marketplaces_set.add("Shopee")
        elif t == "mercado_livre":
            marketplaces_set.add("Mercado Livre")
        else:
            marketplaces_set.add("Avulso")

        if dias <= 1:
            bands[0]["count"] += 1
        elif dias <= 2:
            bands[1]["count"] += 1
        elif dias <= 3:
            bands[2]["count"] += 1
        else:
            bands[3]["count"] += 1

        data_coleta_str = d.strftime("%d/%m") if d else ""
        marketplace_label = "Shopee" if t == "shopee" else ("Mercado Livre" if t == "mercado_livre" else "Avulso")
        status_real = (s.status or "coletado").strip() or "coletado"
        packages.append({
            "id": str(s.id_saida),
            "cliente_base": (s.base or "").strip() or "-",
            "codigo_pacote": (s.codigo or "").strip() or "-",
            "marketplace": marketplace_label,
            "data_coleta": data_coleta_str,
            "dias_em_fila": dias,
            "status": status_real,
        })

    fifo_marketplaces = sorted(marketplaces_set) if marketplaces_set else ["Shopee", "Mercado Livre", "Avulso"]

    # --- 8. Evolução diária (últimos 7 dias) ---
    daily_evolution: List[DailyEvolutionItemOut] = []
    for i in range(7):
        d = periodo_7d_inicio + timedelta(days=i)
        dt_d_start = datetime.combine(d, time.min)
        dt_d_end = datetime.combine(d, time.max)

        stmt_c_d = (
            select(Coleta)
            .where(Coleta.sub_base == sub_base)
            .where(Coleta.timestamp >= dt_d_start)
            .where(Coleta.timestamp <= dt_d_end)
            .where(
                (Coleta.shopee != 0)
                | (Coleta.mercado_livre != 0)
                | (Coleta.avulso != 0)
                | (Coleta.valor_total != 0)
            )
        )
        rows_c_d = db.execute(stmt_c_d).scalars().all()
        c_d = sum((r.shopee or 0) + (r.mercado_livre or 0) + (r.avulso or 0) for r in rows_c_d)

        stmt_s_d = (
            select(Saida)
            .where(Saida.sub_base == sub_base)
            .where(Saida.data == d)
            .where(Saida.codigo.isnot(None))
            .where(func.lower(Saida.status).in_(STATUS_SAIDAS_VALIDOS))
        )
        rows_s_d = db.execute(stmt_s_d).scalars().all()
        s_d_count = len([r for r in rows_s_d if _deve_exibir_saida(r)])

        taxa_conv = round((s_d_count / c_d * 100), 1) if c_d > 0 else 0.0
        daily_evolution.append(
            DailyEvolutionItemOut(
                date=d.strftime("%d/%m"),
                coletas=c_d,
                saidas=s_d_count,
                taxa_conversao=taxa_conv,
            )
        )

    # --- 9. Ranking motoboys (período atual) ---
    entregador_agg: Dict[str, Dict[str, Any]] = {}  # key: nome normalizado (evita duplicata mesmo id em uns, null em outros)

    from base_parceira_service import nomes_base_por_ids

    nomes_repasse = nomes_base_por_ids(
        db,
        [
            int(s.repasse_base_id)
            for s in saidas_validas
            if getattr(s, "repasse_base_id", None) is not None
        ],
    )
    for s in saidas_validas:
        rid = getattr(s, "repasse_base_id", None)
        if rid is not None:
            nome = (nomes_repasse.get(int(rid)) or s.entregador or "").strip() or "Sem nome"
        else:
            nome = (s.entregador or "").strip() or "Sem nome"
        key = (nome.strip().upper() or "S/N").replace("  ", " ")  # nome normalizado como chave única

        if key not in entregador_agg:
            entregador_agg[key] = {
                "nome": nome,
                "entregas": 0,
                "dias": set(),
                "entregues": 0,
            }
        entregador_agg[key]["entregas"] += 1
        if s.timestamp:
            entregador_agg[key]["dias"].add(s.timestamp.date() if hasattr(s.timestamp, "date") else s.timestamp)
        if (s.status or "").lower() == "entregue":
            entregador_agg[key]["entregues"] += 1

    ranking_motoboys = []
    for idx, (key, agg) in enumerate(
        sorted(entregador_agg.items(), key=lambda x: -x[1]["entregas"])[:10]
    ):
        total_e = agg["entregas"]
        entregues_e = agg["entregues"]
        taxa_s = round((entregues_e / total_e * 100), 1) if total_e > 0 else 0
        ranking_motoboys.append(
            RankingMotoboyOut(
                id=key,
                nome=agg["nome"],
                entregas=total_e,
                nivel=min(10, max(1, (idx + 1) * 2)),
                dias_ativos=len(agg["dias"]),
                taxa_sucesso=taxa_s,
            )
        )

    # --- 10. Ranking bases ---
    base_agg: Dict[str, Dict[str, Any]] = {}
    for c in rows_coletas:
        b = (c.base or "").strip().upper() or "S/D"
        if b not in base_agg:
            base_agg[b] = {"coletas": 0, "saidas": 0, "shopee": 0, "ml": 0, "avulso": 0}
        base_agg[b]["coletas"] += (c.shopee or 0) + (c.mercado_livre or 0) + (c.avulso or 0)

    for s in saidas_validas:
        b = (s.base or "").strip().upper() or "S/D"
        if b not in base_agg:
            base_agg[b] = {"coletas": 0, "saidas": 0, "shopee": 0, "ml": 0, "avulso": 0}
        base_agg[b]["saidas"] += 1
        t = _classify_servico(s.servico)
        if t == "shopee":
            base_agg[b]["shopee"] += 1
        elif t == "mercado_livre":
            base_agg[b]["ml"] += 1
        else:
            base_agg[b]["avulso"] += 1

    ranking_bases = []
    for idx, (nome, agg) in enumerate(
        sorted(base_agg.items(), key=lambda x: -(x[1].get("saidas", 0) or x[1].get("coletas", 0)))[:10]
    ):
        saidas_b = agg.get("saidas", 0)
        coletas_b = agg.get("coletas", 0)
        ranking_bases.append(
            RankingBaseOut(
                id=str(idx + 1),
                nome=nome,
                coletas=coletas_b,
                saidas=saidas_b,
                shopee=agg.get("shopee", 0),
                mercado_livre=agg.get("ml", 0),
                avulso=agg.get("avulso", 0),
            )
        )

    return Visao360Response(
        status_operacional=StatusOperacionalOut(
            coletas_dia=total_coletas,
            saidas_dia=total_saidas,
            entregadores_ativos=entregadores_ativos,
            bases_ativas=bases_ativas,
            cancelamentos_dia=cancelamentos,
        ),
        capacidade=CapacidadeOut(
            demanda=total_coletas,
            capacidade_calculada=capacidade,
            saturacao_pct=saturacao,
            media_entregas_por_rota=float(media_rota),
        ),
        aceitacao=AceitacaoOut(taxa_aceitacao=taxa_aceitacao, por_marketplace=por_marketplace),
        gap_aceitacao=max(0, total_coletas - total_saidas),
        fifo=FifoOut(
            bands=[FifoBandOut(label=b["label"], count=b["count"]) for b in bands],
            packages=[FifoPackageOut(**p) for p in packages[:20]],
            marketplaces=fifo_marketplaces,
            total_parados=len(packages),
        ),
        sla_estimado=SlaEstimadoOut(
            taxa_aceitacao=taxa_aceitacao,
            taxa_sucesso_historica=taxa_sucesso_historica,
            sla_estimado_pct=sla_estimado_pct,
        ),
        daily_evolution=daily_evolution,
        ranking_motoboys=ranking_motoboys,
        ranking_bases=ranking_bases,
    )


# =============================================================================
# Dashboard de Coletas — PROMESSA + ORIGEM + VOLUME (apenas coletas)
# Acesso: ignorar_coleta=false, role 0 ou 1
# =============================================================================


class DashboardColetasBasesSemColetasPorDataOut(BaseModel):
    data: str
    bases: List[str]


class DashboardColetasBasesPorDiaOut(BaseModel):
    data: str
    bases_com_coletas: int
    bases_sem_coletas: int
    bases_com_coletas_lista: List[str] = []
    bases_sem_coletas_lista: List[str] = []


class DashboardColetasCardsOut(BaseModel):
    shopee: int
    mercado_livre: int
    avulso: int
    cancelados: int
    total_coletas: int
    valor_total: float
    valor_shopee: float = 0.0
    valor_mercado_livre: float = 0.0
    valor_avulso: float = 0.0
    taxa_cancelamento: float
    bases_total_ativas: int = 0
    bases_com_coletas: int = 0
    bases_sem_coletas: int = 0
    bases_sem_coletas_lista: List[str] = []
    bases_sem_coletas_detalhe: List[DashboardColetasBasesSemColetasPorDataOut] = []
    bases_por_dia: List[DashboardColetasBasesPorDiaOut] = []


class DashboardColetasChartItemOut(BaseModel):
    date: str
    shopee: int
    mercado_livre: int
    avulso: int
    valor_total: float = 0.0


class DashboardColetasRankingBaseOut(BaseModel):
    nome: str
    coletas: int
    shopee: int
    mercado_livre: int
    avulso: int
    valor_total: float
    pct_total: float
    variacao_pct: Optional[float] = None


class DashboardColetasConcentracaoOut(BaseModel):
    top1_base_nome: str
    top1_base_pct: float
    top1_servico_nome: str
    top1_servico_pct: float


class DashboardColetasResponse(BaseModel):
    cards: DashboardColetasCardsOut
    chart_data: List[DashboardColetasChartItemOut]
    ranking_bases: List[DashboardColetasRankingBaseOut]
    concentracao: DashboardColetasConcentracaoOut


@router.get("/coletas", response_model=DashboardColetasResponse)
def get_dashboard_coletas(
    request: Request,
    data_inicio: Optional[date] = Query(None),
    data_fim: Optional[date] = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Dashboard de Coletas: promessa, origem e volume.
    Acesso: owner ignorar_coleta=false OU (ignorar_coleta=true e modo_operacao=coleta_manual), role 0 ou 1.
    """
    ignorar_coleta = bool(getattr(request.state, "ignorar_coleta", True))
    modo_operacao = getattr(current_user, "modo_operacao", None) or "codigo"
    role = int(getattr(current_user, "role", 99))
    coleta_ativa = not ignorar_coleta or (ignorar_coleta and modo_operacao == "coleta_manual")
    if not coleta_ativa:
        raise HTTPException(
            status_code=403,
            detail="Dashboard de Coletas disponível apenas para operações com coleta ativa.",
        )
    if role not in (0, 1):
        raise HTTPException(
            status_code=403,
            detail="Acesso restrito a administradores.",
        )

    sub_base = _sub_base(current_user)
    hoje = date.today()

    if data_inicio is None:
        data_inicio = hoje
    if data_fim is None:
        data_fim = hoje
    if data_inicio > data_fim:
        data_inicio, data_fim = data_fim, data_inicio

    dt_start = datetime.combine(data_inicio, time.min)
    dt_end = datetime.combine(data_fim, time(23, 59, 59))
    delta_days = (data_fim - data_inicio).days + 1

    # Período anterior (mesmo número de dias)
    data_fim_ant = data_inicio - timedelta(days=1)
    data_inicio_ant = data_fim_ant - timedelta(days=delta_days - 1)
    dt_start_ant = datetime.combine(data_inicio_ant, time.min)
    dt_end_ant = datetime.combine(data_fim_ant, time(23, 59, 59))

    # --- Coletas do período atual ---
    stmt_c = (
        select(Coleta)
        .where(Coleta.sub_base == sub_base)
        .where(Coleta.timestamp >= dt_start)
        .where(Coleta.timestamp <= dt_end)
        .where(
            (Coleta.shopee != 0)
            | (Coleta.mercado_livre != 0)
            | (Coleta.avulso != 0)
            | (Coleta.valor_total != 0)
        )
    )
    rows_coletas = db.execute(stmt_c).scalars().all()

    # --- Coletas do período anterior (para variação) ---
    stmt_c_ant = (
        select(Coleta)
        .where(Coleta.sub_base == sub_base)
        .where(Coleta.timestamp >= dt_start_ant)
        .where(Coleta.timestamp <= dt_end_ant)
        .where(
            (Coleta.shopee != 0)
            | (Coleta.mercado_livre != 0)
            | (Coleta.avulso != 0)
            | (Coleta.valor_total != 0)
        )
    )
    rows_coletas_ant = db.execute(stmt_c_ant).scalars().all()

    # --- Cancelados (tabela Saida) — por dia civil ---
    stmt_cancel = (
        select(Saida)
        .where(Saida.sub_base == sub_base)
        .where(func.lower(Saida.status) == STATUS_CANCELADO)
        .where(Saida.data >= data_inicio)
        .where(Saida.data <= data_fim)
    )
    cancelados_rows = db.execute(stmt_cancel).scalars().all()
    total_cancelados = len(cancelados_rows)

    # --- Totais e cards ---
    shopee = sum(c.shopee or 0 for c in rows_coletas)
    ml = sum(c.mercado_livre or 0 for c in rows_coletas)
    avulso = sum(c.avulso or 0 for c in rows_coletas)
    total_coletas = shopee + ml + avulso
    valor_total = 0.0
    valor_shopee = 0.0
    valor_ml = 0.0
    valor_avulso = 0.0
    for c in rows_coletas:
        vt = float(c.valor_total or 0)
        valor_total += vt
        tq = (c.shopee or 0) + (c.mercado_livre or 0) + (c.avulso or 0)
        if tq > 0 and vt > 0:
            valor_shopee += vt * (c.shopee or 0) / tq
            valor_ml += vt * (c.mercado_livre or 0) / tq
            valor_avulso += vt * (c.avulso or 0) / tq
    taxa_cancelamento = round(
        (total_cancelados / total_coletas * 100), 1
    ) if total_coletas > 0 else 0.0

    # --- Bases ativas: sempre do cadastro (BasePreco ativo), mesma query que GET /base/?status=ativo ---
    sub_base_bases = _resolve_user_sub_base(db, current_user)
    stmt_bases = (
        select(BasePreco)
        .where(BasePreco.sub_base == sub_base_bases)
        .where(BasePreco.ativo.is_(True))
        .where(BasePreco.base.isnot(None))
    )
    rows_bases = db.scalars(stmt_bases).all()
    todas_bases_set = {
        str(b.base).strip().upper()
        for b in rows_bases
        if b and b.base and str(b.base).strip()
    }
    bases_com_coletas_set = {
        (c.base or "").strip().upper() or "S/D"
        for c in rows_coletas
        if (c.base or "").strip()
    }
    bases_sem_coletas_set = todas_bases_set - bases_com_coletas_set
    bases_sem_coletas_lista = sorted(bases_sem_coletas_set)

    # bases_total_ativas = sempre do cadastro (BasePreco ativo), nunca zero "por falta de coleta"
    bases_total_ativas = len(todas_bases_set)

    bases_sem_coletas_detalhe: List[Dict[str, Any]] = []
    bases_por_dia_list: List[Dict[str, Any]] = []
    if delta_days > 1:
        # Por dia: bases com/sem coletas (para gráfico e drill-down)
        bases_por_dia_map: Dict[str, set] = {}
        for c in rows_coletas:
            d = (c.timestamp.date() if hasattr(c.timestamp, "date") else c.timestamp).isoformat()
            b = (c.base or "").strip().upper()
            if b:
                if d not in bases_por_dia_map:
                    bases_por_dia_map[d] = set()
                bases_por_dia_map[d].add(b)
        for d in sorted(
            (data_inicio + timedelta(days=i)).isoformat()
            for i in range(delta_days)
        ):
            com_dia = bases_por_dia_map.get(d, set())
            sem_dia_set = todas_bases_set - com_dia
            sem_dia = sorted(sem_dia_set)
            bases_por_dia_list.append({
                "data": d,
                "bases_com_coletas": len(com_dia),
                "bases_sem_coletas": len(sem_dia_set),
                "bases_com_coletas_lista": sorted(com_dia),
                "bases_sem_coletas_lista": sem_dia,
            })
            if sem_dia:
                bases_sem_coletas_detalhe.append(
                    {"data": d, "bases": sem_dia}
                )

    cards = DashboardColetasCardsOut(
        shopee=shopee,
        mercado_livre=ml,
        avulso=avulso,
        cancelados=total_cancelados,
        total_coletas=total_coletas,
        valor_total=valor_total,
        valor_shopee=valor_shopee,
        valor_mercado_livre=valor_ml,
        valor_avulso=valor_avulso,
        taxa_cancelamento=taxa_cancelamento,
        bases_total_ativas=bases_total_ativas,
        bases_com_coletas=len(bases_com_coletas_set),
        bases_sem_coletas=len(bases_sem_coletas_lista),
        bases_sem_coletas_lista=bases_sem_coletas_lista,
        bases_sem_coletas_detalhe=[
            DashboardColetasBasesSemColetasPorDataOut(data=x["data"], bases=x["bases"])
            for x in bases_sem_coletas_detalhe
        ],
        bases_por_dia=[
            DashboardColetasBasesPorDiaOut(
                data=x["data"],
                bases_com_coletas=x["bases_com_coletas"],
                bases_sem_coletas=x["bases_sem_coletas"],
                bases_com_coletas_lista=x.get("bases_com_coletas_lista", []),
                bases_sem_coletas_lista=x.get("bases_sem_coletas_lista", []),
            )
            for x in bases_por_dia_list
        ],
    )

    # --- Chart por dia ---
    mapa_dia: Dict[str, Dict[str, Any]] = {}
    for c in rows_coletas:
        d = (c.timestamp.date() if hasattr(c.timestamp, "date") else c.timestamp).isoformat()
        if d not in mapa_dia:
            mapa_dia[d] = {"shopee": 0, "mercado_livre": 0, "avulso": 0, "valor_total": 0.0}
        mapa_dia[d]["shopee"] += c.shopee or 0
        mapa_dia[d]["mercado_livre"] += c.mercado_livre or 0
        mapa_dia[d]["avulso"] += c.avulso or 0
        mapa_dia[d]["valor_total"] += float(c.valor_total or 0)

    chart_data = []
    for d in sorted(mapa_dia.keys()):
        v = mapa_dia[d]
        chart_data.append(
            DashboardColetasChartItemOut(
                date=d[8:10] + "/" + d[5:7],
                shopee=v["shopee"],
                mercado_livre=v["mercado_livre"],
                avulso=v["avulso"],
                valor_total=round(v.get("valor_total", 0.0), 2),
            )
        )

    # --- Ranking por base (atual) ---
    base_agg: Dict[str, Dict[str, Any]] = {}
    for c in rows_coletas:
        b = (c.base or "").strip().upper() or "S/D"
        if b not in base_agg:
            base_agg[b] = {"coletas": 0, "shopee": 0, "ml": 0, "avulso": 0, "valor": 0.0}
        base_agg[b]["coletas"] += (c.shopee or 0) + (c.mercado_livre or 0) + (c.avulso or 0)
        base_agg[b]["shopee"] += c.shopee or 0
        base_agg[b]["ml"] += c.mercado_livre or 0
        base_agg[b]["avulso"] += c.avulso or 0
        base_agg[b]["valor"] += float(c.valor_total or 0)

    # --- Ranking por base (anterior, para variação) ---
    base_agg_ant: Dict[str, int] = {}
    for c in rows_coletas_ant:
        b = (c.base or "").strip().upper() or "S/D"
        base_agg_ant[b] = base_agg_ant.get(b, 0) + (c.shopee or 0) + (c.mercado_livre or 0) + (c.avulso or 0)

    ranking_bases = []
    for nome, agg in sorted(base_agg.items(), key=lambda x: -x[1]["coletas"])[:10]:
        coletas_b = agg["coletas"]
        pct_total = round((coletas_b / total_coletas * 100), 0) if total_coletas > 0 else 0
        ant = base_agg_ant.get(nome, 0)
        variacao_pct = None
        if ant > 0:
            variacao_pct = round(((coletas_b - ant) / ant * 100), 1)

        ranking_bases.append(
            DashboardColetasRankingBaseOut(
                nome=nome,
                coletas=coletas_b,
                shopee=agg["shopee"],
                mercado_livre=agg["ml"],
                avulso=agg["avulso"],
                valor_total=agg["valor"],
                pct_total=pct_total,
                variacao_pct=variacao_pct,
            )
        )

    # --- Concentração ---
    top1_base_nome = "-"
    top1_base_pct = 0.0
    if ranking_bases:
        top1_base_nome = ranking_bases[0].nome
        top1_base_pct = ranking_bases[0].pct_total

    servicos = [("Shopee", shopee), ("Mercado Livre", ml), ("Avulso", avulso)]
    servicos.sort(key=lambda x: -x[1])
    top1_servico_nome = servicos[0][0] if servicos else "-"
    top1_servico_pct = round(
        (servicos[0][1] / total_coletas * 100), 0
    ) if total_coletas > 0 and servicos else 0.0

    concentracao = DashboardColetasConcentracaoOut(
        top1_base_nome=top1_base_nome,
        top1_base_pct=top1_base_pct,
        top1_servico_nome=top1_servico_nome,
        top1_servico_pct=top1_servico_pct,
    )

    return DashboardColetasResponse(
        cards=cards,
        chart_data=chart_data,
        ranking_bases=ranking_bases,
        concentracao=concentracao,
    )


# =============================================================================
# Dashboard de Saídas — APENAS ENTREGAS (roles 0 e 1, sem checar ignorar_coleta)
# Landing page quando owner tem ignorar_coleta=true
# =============================================================================


def _decimal(v) -> Decimal:
    try:
        return Decimal(str(v or 0))
    except Exception:
        return Decimal("0")


class DashboardSaidasCardsOut(BaseModel):
    total_saidas: int
    custo_total: Decimal
    custo_medio: Decimal
    entregadores_ativos: int
    cancelamentos: int
    taxa_cancelamento: float


class DashboardSaidasPorMarketplaceOut(BaseModel):
    nome: str  # Shopee | Mercado Livre | Avulso
    qty: int
    valor: Decimal
    pct: float
    entregues_d0: int = 0
    entregues_d1: int = 0
    pct_d0: float = 0.0
    pct_d1: float = 0.0
    estado_d1: str = "fechado"


class DashboardSaidasEvolucaoOut(BaseModel):
    date: str
    shopee: int
    mercado_livre: int
    avulso: int
    valor_total: Decimal
    entradas: int = 0


class DashboardSaidasRankingEntregadorOut(BaseModel):
    id_entregador: Optional[int] = None
    id_motoboy: Optional[int] = None
    nome: str
    volume: int
    custo: Decimal
    shopee: int
    mercado_livre: int
    avulso: int


class DashboardSaidasRankingBaseOut(BaseModel):
    base: str
    volume: int
    pct: float


class DashboardEntradaMarketplaceOut(BaseModel):
    nome: str  # Shopee | Mercado Livre | Avulso
    qty: int
    pct: float


class DashboardEntradaNaBaseDiaOut(BaseModel):
    date: str  # YYYY-MM-DD (data operacional do pacote)
    qty: int


class DashboardEntradaOut(BaseModel):
    total_entradas: int
    ainda_na_base: int
    ainda_na_base_detalhe: List[DashboardEntradaNaBaseDiaOut] = []
    ainda_na_base_por_marketplace: List[DashboardEntradaMarketplaceOut] = []
    cancelados_apos_entrada: int = 0
    cancelados_apos_entrada_por_marketplace: List[DashboardEntradaMarketplaceOut] = []
    total_saidas: int
    taxa_saida_pct: float
    gap_entrada_saida: int
    por_marketplace: List[DashboardEntradaMarketplaceOut]
    # Pacotes lidos: Entradas ∪ Coletas por leitura, sem coleta manual (card "Total que entrou").
    volume_que_entrou: int = 0
    # Soma agregada das coletas, inclusive manuais.
    total_coletas: int = 0
    # Coletados por leitura sem entrada no período: coletas_sem_entrada + total_entradas = volume_que_entrou.
    coletas_sem_entrada: int = 0
    volume_que_entrou_por_marketplace: List[DashboardEntradaMarketplaceOut] = []


class DashboardPrazoOut(BaseModel):
    total: int = 0
    entregues_d0: int = 0
    entregues_d1: int = 0
    em_aberto: int = 0
    fora: int = 0
    pct_d0: float = 0.0
    pct_d1: float = 0.0
    estado_d1: str = "fechado"


class DashboardSaidasResponse(BaseModel):
    cards: DashboardSaidasCardsOut
    por_marketplace: List[DashboardSaidasPorMarketplaceOut]
    evolucao_diaria: List[DashboardSaidasEvolucaoOut]
    ranking_entregadores: List[DashboardSaidasRankingEntregadorOut]
    ranking_bases: List[DashboardSaidasRankingBaseOut]
    entrada_habilitada: bool = False
    entrada: Optional[DashboardEntradaOut] = None
    prazo: Optional[DashboardPrazoOut] = None


@router.get("/saidas", response_model=DashboardSaidasResponse)
def get_dashboard_saidas(
    data_inicio: Optional[date] = Query(None, description="Data inicial (YYYY-MM-DD)"),
    data_fim: Optional[date] = Query(None, description="Data final (YYYY-MM-DD)"),
    modo_entregas: str = Query("saiu", description="Base de contagem: 'saiu'/'operacional' (status operacionais válidos) ou 'entregue'"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Dashboard de saídas (entregas). Acesso: roles 0 e 1. Não checa ignorar_coleta."""
    if current_user.role not in (0, 1):
        raise HTTPException(403, "Acesso restrito a owners e admins.")
    sub_base = _sub_base(current_user)
    today = date.today()
    if data_inicio is None:
        data_inicio = today - timedelta(days=29)
    if data_fim is None:
        data_fim = today
    if data_inicio > data_fim:
        data_inicio, data_fim = data_fim, data_inicio
    modo = (modo_entregas or "saiu").strip().lower()
    if modo not in ("saiu", "operacional", "entregue"):
        modo = "saiu"
    # Saídas válidas (saiu, entregue) e canceladas no período — por dia civil
    stmt_saidas = select(Saida).where(
        Saida.sub_base == sub_base,
        Saida.data >= data_inicio,
        Saida.data <= data_fim,
        Saida.codigo.isnot(None),
    )
    rows_saidas = db.execute(stmt_saidas).scalars().all()
    rows_validas = [s for s in rows_saidas if _saida_conta_para_indicador(s, modo)]
    cancelamentos = sum(1 for s in rows_saidas if (s.status or "").lower() in ("cancelado", "cancelada"))
    total_saidas = len(rows_validas)
    actor_por_saida: Dict[int, tuple] = {}
    for s in rows_validas:
        actor_por_saida[int(s.id_saida)] = _resolve_actor_saida(db, sub_base, s)
    taxa_cancelamento = round((cancelamentos / (total_saidas + cancelamentos) * 100), 1) if (total_saidas + cancelamentos) > 0 else 0.0

    # Entregadores/motoboys ativos no período (que tiveram ao menos uma saída)
    atores_ativos = set()  # ("e", eid) ou ("m", mid)
    for s in rows_validas:
        eid, mid = actor_por_saida.get(int(s.id_saida), (None, None))
        if eid is not None:
            atores_ativos.add(("e", eid))
        elif mid is not None:
            atores_ativos.add(("m", mid))
    entregadores_ativos = len(atores_ativos)

    # Custo por saída (preço entregador ou preço global motoboy)
    cache_precos: Dict[tuple, Dict[str, Decimal]] = {}  # ("e", eid) ou ("m", mid) -> precos
    custo_total = Decimal("0")
    for s in rows_validas:
        eid, mid = actor_por_saida.get(int(s.id_saida), (None, None))
        if eid is None and mid is None:
            continue
        key = ("e", eid) if eid is not None else ("m", mid)
        if key not in cache_precos:
            try:
                if eid is not None:
                    cache_precos[key] = resolver_precos_entregador(db, eid, sub_base)
                else:
                    cache_precos[key] = resolver_precos_motoboy(db, sub_base)
            except Exception:
                cache_precos[key] = {"shopee_valor": Decimal("0"), "ml_valor": Decimal("0"), "avulso_valor": Decimal("0")}
        precos = cache_precos[key]
        tipo = _normalizar_servico(s.servico)
        if tipo == "shopee":
            custo_total += _decimal(precos.get("shopee_valor", 0))
        elif tipo == "flex":
            custo_total += _decimal(precos.get("ml_valor", 0))
        else:
            custo_total += _decimal(precos.get("avulso_valor", 0))
    custo_total = custo_total.quantize(Decimal("0.01"))
    custo_medio = (custo_total / total_saidas).quantize(Decimal("0.01")) if total_saidas > 0 else Decimal("0")

    # Por marketplace
    shopee_qty = sum(1 for s in rows_validas if _classify_servico(s.servico) == "shopee")
    ml_qty = sum(1 for s in rows_validas if _classify_servico(s.servico) == "mercado_livre")
    avulso_qty = total_saidas - shopee_qty - ml_qty
    # Valor por marketplace: rateio proporcional ao custo total
    shopee_valor = (custo_total * shopee_qty / total_saidas).quantize(Decimal("0.01")) if total_saidas > 0 else Decimal("0")
    ml_valor = (custo_total * ml_qty / total_saidas).quantize(Decimal("0.01")) if total_saidas > 0 else Decimal("0")
    avulso_valor = custo_total - shopee_valor - ml_valor
    pct_shopee = round(shopee_qty / total_saidas * 100, 1) if total_saidas > 0 else 0.0
    pct_ml = round(ml_qty / total_saidas * 100, 1) if total_saidas > 0 else 0.0
    pct_avulso = round(avulso_qty / total_saidas * 100, 1) if total_saidas > 0 else 0.0

    # Prazo D+0/D+1: coorte operacional (ignora interruptor "Entregue (app)")
    rows_prazo = [s for s in rows_saidas if _saida_conta_para_indicador(s, "operacional")]
    ids_prazo = [int(s.id_saida) for s in rows_prazo]
    cache_entregue_prazo: Dict[int, object] = {}
    if ids_prazo:
        stmt_entregue_prazo = (
            select(SaidaHistorico.id_saida, func.max(SaidaHistorico.timestamp).label("ts"))
            .where(SaidaHistorico.id_saida.in_(ids_prazo))
            .where(SaidaHistorico.evento == "entregue")
            .group_by(SaidaHistorico.id_saida)
        )
        for row in db.execute(stmt_entregue_prazo).all():
            cache_entregue_prazo[int(row.id_saida)] = row.ts
    hoje_sp = dia_civil_sp(datetime.now(OPERACAO_TZ)) or date.today()

    def _pares_prazo(subset):
        pares = []
        for s in subset:
            data_saida = s.data or dia_civil_sp(getattr(s, "timestamp", None))
            ts = cache_entregue_prazo.get(int(s.id_saida))
            if ts is None:
                ts = getattr(s, "data_hora_entrega", None)
            pares.append((data_saida, dia_civil_sp(ts)))
        return pares

    def _prazo_out(subset) -> DashboardPrazoOut:
        resumo = agregar_prazo(_pares_prazo(subset), hoje_sp, data_referencia=data_fim)
        return DashboardPrazoOut(
            total=resumo.total,
            entregues_d0=resumo.entregues_d0,
            entregues_d1=resumo.entregues_d1,
            em_aberto=resumo.em_aberto,
            fora=resumo.fora,
            pct_d0=resumo.pct_d0,
            pct_d1=resumo.pct_d1,
            estado_d1=resumo.estado_d1,
        )

    prazo_total = _prazo_out(rows_prazo)
    prazo_shopee = _prazo_out([s for s in rows_prazo if _classify_servico(s.servico) == "shopee"])
    prazo_ml = _prazo_out([s for s in rows_prazo if _classify_servico(s.servico) == "mercado_livre"])
    prazo_avulso = _prazo_out([s for s in rows_prazo if _classify_servico(s.servico) == "avulso"])

    por_marketplace = [
        DashboardSaidasPorMarketplaceOut(
            nome="Shopee",
            qty=shopee_qty,
            valor=shopee_valor,
            pct=pct_shopee,
            entregues_d0=prazo_shopee.entregues_d0,
            entregues_d1=prazo_shopee.entregues_d1,
            pct_d0=prazo_shopee.pct_d0,
            pct_d1=prazo_shopee.pct_d1,
            estado_d1=prazo_shopee.estado_d1,
        ),
        DashboardSaidasPorMarketplaceOut(
            nome="Mercado Livre",
            qty=ml_qty,
            valor=ml_valor,
            pct=pct_ml,
            entregues_d0=prazo_ml.entregues_d0,
            entregues_d1=prazo_ml.entregues_d1,
            pct_d0=prazo_ml.pct_d0,
            pct_d1=prazo_ml.pct_d1,
            estado_d1=prazo_ml.estado_d1,
        ),
        DashboardSaidasPorMarketplaceOut(
            nome="Avulso",
            qty=avulso_qty,
            valor=avulso_valor,
            pct=pct_avulso,
            entregues_d0=prazo_avulso.entregues_d0,
            entregues_d1=prazo_avulso.entregues_d1,
            pct_d0=prazo_avulso.pct_d0,
            pct_d1=prazo_avulso.pct_d1,
            estado_d1=prazo_avulso.estado_d1,
        ),
    ]

    # Evolução diária
    evolucao_map: Dict[str, Dict[str, Any]] = {}
    for d in range((data_fim - data_inicio).days + 1):
        dt = data_inicio + timedelta(days=d)
        key = dt.isoformat()
        evolucao_map[key] = {
            "date": key,
            "shopee": 0,
            "mercado_livre": 0,
            "avulso": 0,
            "valor_total": Decimal("0"),
            "entradas": 0,
        }
    for s in rows_validas:
        eid, mid = actor_por_saida.get(int(s.id_saida), (None, None))
        if eid is None and mid is None:
            continue
        key = ("e", eid) if eid is not None else ("m", mid)
        if key not in cache_precos:
            try:
                if eid is not None:
                    cache_precos[key] = resolver_precos_entregador(db, eid, sub_base)
                else:
                    cache_precos[key] = resolver_precos_motoboy(db, sub_base)
            except Exception:
                cache_precos[key] = {"shopee_valor": Decimal("0"), "ml_valor": Decimal("0"), "avulso_valor": Decimal("0")}
        precos = cache_precos[key]
        tipo = _normalizar_servico(s.servico)
        if tipo == "shopee":
            v = _decimal(precos.get("shopee_valor", 0))
        elif tipo == "flex":
            v = _decimal(precos.get("ml_valor", 0))
        else:
            v = _decimal(precos.get("avulso_valor", 0))
        date_key = (s.data or s.timestamp.date()).isoformat()
        if date_key in evolucao_map:
            if _classify_servico(s.servico) == "shopee":
                evolucao_map[date_key]["shopee"] += 1
            elif _classify_servico(s.servico) == "mercado_livre":
                evolucao_map[date_key]["mercado_livre"] += 1
            else:
                evolucao_map[date_key]["avulso"] += 1
            evolucao_map[date_key]["valor_total"] += v

    # Bloco de entrada (somente se owner registra entrada)
    entrada_habilitada = _owner_entrada_habilitada(db, sub_base, current_user)
    entrada_out: Optional[DashboardEntradaOut] = None
    if entrada_habilitada:
        start_hist, end_hist = _bounds_periodo_operacional(data_inicio, data_fim)
        rows_entrada = db.execute(
            select(
                Saida.servico,
                SaidaHistorico.timestamp,
                SaidaHistorico.id_saida,
            )
            .join(Saida, Saida.id_saida == SaidaHistorico.id_saida)
            .where(
                Saida.sub_base == sub_base,
                SaidaHistorico.evento == "entrada_base",
                SaidaHistorico.timestamp >= start_hist,
                SaidaHistorico.timestamp < end_hist,
            )
        ).all()

        # 1ª entrada do pacote no período (evita duplicar se houver reprocessamento)
        primeira_entrada: Dict[int, tuple] = {}
        for servico, ts, id_saida in rows_entrada:
            sid = int(id_saida)
            if sid not in primeira_entrada or (ts and ts < primeira_entrada[sid][1]):
                primeira_entrada[sid] = (servico, ts)

        ent_shopee = ent_ml = ent_avulso = 0
        for servico, ts in primeira_entrada.values():
            bucket = _classify_servico(servico)
            if bucket == "shopee":
                ent_shopee += 1
            elif bucket == "mercado_livre":
                ent_ml += 1
            else:
                ent_avulso += 1
            if ts is not None:
                # timestamp naive em horário de Brasília (mesmo padrão de entradas_routes)
                dia_key = ts.date().isoformat() if hasattr(ts, "date") else None
                if dia_key and dia_key in evolucao_map:
                    evolucao_map[dia_key]["entradas"] += 1

        total_entradas = ent_shopee + ent_ml + ent_avulso
        # Estoque na base no período (Saida.data): NA_BASE + coletado (sem saída)
        rows_na_base = listar_ainda_na_base(
            db, sub_base, data_inicio, data_fim, incluir_coletado=True
        )
        ainda_na_base = len(rows_na_base)
        ainda_na_base_detalhe = [
            DashboardEntradaNaBaseDiaOut(date=d, qty=q)
            for d, q in detalhe_ainda_na_base_por_dia(rows_na_base)
        ]
        nb_counts = contar_ainda_na_base_por_marketplace(rows_na_base)
        nb_shopee = nb_counts["shopee"]
        nb_ml = nb_counts["mercado_livre"]
        nb_avulso = nb_counts["avulso"]
        rows_cancelados = listar_cancelados_apos_entrada(db, sub_base, primeira_entrada.keys())
        cancelados_apos_entrada = len(rows_cancelados)
        cancelados_ids = {int(s.id_saida) for s in rows_cancelados}
        canc_counts = contar_cancelados_apos_entrada_por_marketplace(primeira_entrada, cancelados_ids)
        canc_shopee = canc_counts["shopee"]
        canc_ml = canc_counts["mercado_livre"]
        canc_avulso = canc_counts["avulso"]
        pct_nb_shopee = round(nb_shopee / ainda_na_base * 100, 1) if ainda_na_base > 0 else 0.0
        pct_nb_ml = round(nb_ml / ainda_na_base * 100, 1) if ainda_na_base > 0 else 0.0
        pct_nb_avulso = round(nb_avulso / ainda_na_base * 100, 1) if ainda_na_base > 0 else 0.0
        pct_e_shopee = round(ent_shopee / total_entradas * 100, 1) if total_entradas > 0 else 0.0
        pct_e_ml = round(ent_ml / total_entradas * 100, 1) if total_entradas > 0 else 0.0
        pct_e_avulso = round(ent_avulso / total_entradas * 100, 1) if total_entradas > 0 else 0.0
        pct_c_shopee = round(canc_shopee / cancelados_apos_entrada * 100, 1) if cancelados_apos_entrada > 0 else 0.0
        pct_c_ml = round(canc_ml / cancelados_apos_entrada * 100, 1) if cancelados_apos_entrada > 0 else 0.0
        pct_c_avulso = round(canc_avulso / cancelados_apos_entrada * 100, 1) if cancelados_apos_entrada > 0 else 0.0

        _, total_coletas_vol, _ = calcular_volume_que_entrou(db, sub_base, data_inicio, data_fim)
        coletados_leitura = pacotes_coletados_por_leitura_periodo(db, sub_base, data_inicio, data_fim)
        volume_que_entrou, ids_coleta_sem_entrada = volume_entrou_por_leitura(
            ids_entrada=primeira_entrada.keys(),
            ids_coleta_pacotes=coletados_leitura.keys(),
        )
        vol_mp = {"shopee": ent_shopee, "mercado_livre": ent_ml, "avulso": ent_avulso}
        for sid in ids_coleta_sem_entrada:
            vol_mp[_classify_servico(coletados_leitura.get(sid))] += 1

        def _pct_vol(qty: int) -> float:
            return round(qty / volume_que_entrou * 100, 1) if volume_que_entrou > 0 else 0.0

        taxa_saida_pct = (
            round((total_saidas / volume_que_entrou) * 100, 1) if volume_que_entrou > 0 else 0.0
        )
        gap_entrada_saida = volume_que_entrou - total_saidas

        entrada_out = DashboardEntradaOut(
            total_entradas=total_entradas,
            ainda_na_base=ainda_na_base,
            ainda_na_base_detalhe=ainda_na_base_detalhe,
            ainda_na_base_por_marketplace=[
                DashboardEntradaMarketplaceOut(nome="Shopee", qty=nb_shopee, pct=pct_nb_shopee),
                DashboardEntradaMarketplaceOut(nome="Mercado Livre", qty=nb_ml, pct=pct_nb_ml),
                DashboardEntradaMarketplaceOut(nome="Avulso", qty=nb_avulso, pct=pct_nb_avulso),
            ],
            cancelados_apos_entrada=cancelados_apos_entrada,
            cancelados_apos_entrada_por_marketplace=[
                DashboardEntradaMarketplaceOut(nome="Shopee", qty=canc_shopee, pct=pct_c_shopee),
                DashboardEntradaMarketplaceOut(nome="Mercado Livre", qty=canc_ml, pct=pct_c_ml),
                DashboardEntradaMarketplaceOut(nome="Avulso", qty=canc_avulso, pct=pct_c_avulso),
            ],
            total_saidas=total_saidas,
            taxa_saida_pct=taxa_saida_pct,
            gap_entrada_saida=gap_entrada_saida,
            por_marketplace=[
                DashboardEntradaMarketplaceOut(nome="Shopee", qty=ent_shopee, pct=pct_e_shopee),
                DashboardEntradaMarketplaceOut(nome="Mercado Livre", qty=ent_ml, pct=pct_e_ml),
                DashboardEntradaMarketplaceOut(nome="Avulso", qty=ent_avulso, pct=pct_e_avulso),
            ],
            volume_que_entrou=volume_que_entrou,
            total_coletas=total_coletas_vol,
            coletas_sem_entrada=len(ids_coleta_sem_entrada),
            volume_que_entrou_por_marketplace=[
                DashboardEntradaMarketplaceOut(nome="Shopee", qty=vol_mp["shopee"], pct=_pct_vol(vol_mp["shopee"])),
                DashboardEntradaMarketplaceOut(
                    nome="Mercado Livre", qty=vol_mp["mercado_livre"], pct=_pct_vol(vol_mp["mercado_livre"])
                ),
                DashboardEntradaMarketplaceOut(nome="Avulso", qty=vol_mp["avulso"], pct=_pct_vol(vol_mp["avulso"])),
            ],
        )

    evolucao_diaria = [
        DashboardSaidasEvolucaoOut(
            date=v["date"],
            shopee=v["shopee"],
            mercado_livre=v["mercado_livre"],
            avulso=v["avulso"],
            valor_total=v["valor_total"].quantize(Decimal("0.01")),
            entradas=int(v.get("entradas") or 0),
        )
        for v in sorted(evolucao_map.values(), key=lambda x: x["date"])
    ]

    # Ranking entregadores/motoboys (volume, custo por ator; chave = ("e", eid) ou ("m", mid))
    ent_vol: Dict[tuple, int] = {}
    ent_custo: Dict[tuple, Decimal] = {}
    ent_shopee: Dict[tuple, int] = {}
    ent_ml: Dict[tuple, int] = {}
    ent_avulso: Dict[tuple, int] = {}
    for s in rows_validas:
        eid, mid = actor_por_saida.get(int(s.id_saida), (None, None))
        if eid is None and mid is None:
            continue
        actor_key = ("e", eid) if eid is not None else ("m", mid)
        ent_vol[actor_key] = ent_vol.get(actor_key, 0) + 1
        if actor_key not in cache_precos:
            try:
                if eid is not None:
                    cache_precos[actor_key] = resolver_precos_entregador(db, eid, sub_base)
                else:
                    cache_precos[actor_key] = resolver_precos_motoboy(db, sub_base)
            except Exception:
                cache_precos[actor_key] = {"shopee_valor": Decimal("0"), "ml_valor": Decimal("0"), "avulso_valor": Decimal("0")}
        precos = cache_precos[actor_key]
        tipo = _normalizar_servico(s.servico)
        if tipo == "shopee":
            v = _decimal(precos.get("shopee_valor", 0))
            ent_shopee[actor_key] = ent_shopee.get(actor_key, 0) + 1
        elif tipo == "flex":
            v = _decimal(precos.get("ml_valor", 0))
            ent_ml[actor_key] = ent_ml.get(actor_key, 0) + 1
        else:
            v = _decimal(precos.get("avulso_valor", 0))
            ent_avulso[actor_key] = ent_avulso.get(actor_key, 0) + 1
        ent_custo[actor_key] = ent_custo.get(actor_key, Decimal("0")) + v
    ent_nomes: Dict[tuple, str] = {}
    ent_ids = [k[1] for k in ent_vol if k[0] == "e"]
    motoboy_ids = [k[1] for k in ent_vol if k[0] == "m"]
    ent_map: Dict[int, str] = {}
    if ent_ids:
        rows_ent = db.scalars(select(Entregador).where(Entregador.id_entregador.in_(sorted(set(ent_ids))))).all()
        ent_map = {int(e.id_entregador): (e.nome or f"ID {e.id_entregador}") for e in rows_ent}
    motoboy_nome_map = _carregar_nomes_motoboy_ids(db, motoboy_ids)
    for k in ent_vol:
        if k[0] == "e":
            ent_nomes[k] = ent_map.get(int(k[1]), f"ID {k[1]}")
        else:
            ent_nomes[k] = motoboy_nome_map.get(int(k[1]), _contab_motoboy_nome(db, k[1]))
    ranking_entregadores = [
        DashboardSaidasRankingEntregadorOut(
            id_entregador=actor_key[1] if actor_key[0] == "e" else None,
            id_motoboy=actor_key[1] if actor_key[0] == "m" else None,
            nome=ent_nomes.get(actor_key, ""),
            volume=ent_vol[actor_key],
            custo=ent_custo[actor_key].quantize(Decimal("0.01")),
            shopee=ent_shopee.get(actor_key, 0),
            mercado_livre=ent_ml.get(actor_key, 0),
            avulso=ent_avulso.get(actor_key, 0),
        )
        for actor_key in sorted(ent_vol.keys(), key=lambda x: -ent_vol[x])
    ][:15]

    # Ranking bases (por volume de saídas)
    base_vol: Dict[str, int] = {}
    for s in rows_validas:
        b = (s.base or "").strip() or "(sem base)"
        base_vol[b] = base_vol.get(b, 0) + 1
    total_base = sum(base_vol.values())
    ranking_bases = [
        DashboardSaidasRankingBaseOut(
            base=b,
            volume=v,
            pct=round(v / total_base * 100, 1) if total_base > 0 else 0.0,
        )
        for b, v in sorted(base_vol.items(), key=lambda x: -x[1])
    ][:15]

    cards = DashboardSaidasCardsOut(
        total_saidas=total_saidas,
        custo_total=custo_total,
        custo_medio=custo_medio,
        entregadores_ativos=entregadores_ativos,
        cancelamentos=cancelamentos,
        taxa_cancelamento=taxa_cancelamento,
    )
    return DashboardSaidasResponse(
        cards=cards,
        por_marketplace=por_marketplace,
        evolucao_diaria=evolucao_diaria,
        ranking_entregadores=ranking_entregadores,
        ranking_bases=ranking_bases,
        entrada_habilitada=entrada_habilitada,
        entrada=entrada_out,
        prazo=prazo_total,
    )


# =============================================================================
# Dashboard Admin — supervisão de todos os owners (apenas role 0)
# =============================================================================


class DashboardAdminCardsOut(BaseModel):
    total_coletas: int
    total_entradas: int = 0
    total_saidas: int
    receita_admin: Decimal
    owners_ativos: int


class DashboardAdminVolumeOwnerOut(BaseModel):
    sub_base: str
    coletas: int
    entradas: int = 0
    saidas: int
    receita: Decimal


class DashboardAdminReceitaOwnerOut(BaseModel):
    sub_base: str
    receita: Decimal
    pct: float


class DashboardAdminPerformanceOwnerOut(BaseModel):
    sub_base: str
    tipo: str  # "Coleta" | "Só Saída" | "Entrada" | "Coleta + Entrada"
    coletas: int
    entradas: int = 0
    saidas: int
    base_cobranca: int
    cobranca_coleta: int = 0
    cobranca_entrada: int = 0
    cobranca_saida: int = 0
    base_cobranca_detalhe: str = ""
    receita_admin: Decimal


class DashboardAdminResponse(BaseModel):
    cards: DashboardAdminCardsOut
    volume_por_owner: List[DashboardAdminVolumeOwnerOut]
    receita_por_owner: List[DashboardAdminReceitaOwnerOut]
    performance_por_owner: List[DashboardAdminPerformanceOwnerOut]
    owners: List[Dict[str, Any]]  # [{id_owner, username, sub_base}, ...] para o filtro


@router.get("/admin", response_model=DashboardAdminResponse)
def get_dashboard_admin(
    data_inicio: Optional[date] = Query(None),
    data_fim: Optional[date] = Query(None),
    sub_base: Optional[str] = Query(None, description="Filtro por owner (sub_base)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Dashboard administrativo. Acesso: apenas role 0."""
    if current_user.role != 0:
        raise HTTPException(403, "Acesso restrito ao administrador.")
    today = date.today()
    if data_inicio is None:
        data_inicio = today
    if data_fim is None:
        data_fim = today
    if data_inicio > data_fim:
        data_inicio, data_fim = data_fim, data_inicio
    dt_min = datetime.combine(data_inicio, time.min)
    dt_max = datetime.combine(data_fim, time(23, 59, 59))

    sub_bases_filter = [sub_base] if sub_base and sub_base.strip() else None

    # Considera apenas owners ativos e não marcados como teste
    owners = db.scalars(
        select(Owner).where(
            Owner.ativo.is_(True),
            Owner.teste.is_(False),
        )
    ).all()
    if sub_bases_filter:
        owners = [o for o in owners if o.sub_base in sub_bases_filter]
    sub_bases = [o.sub_base for o in owners if o.sub_base]
    if not sub_bases:
        return DashboardAdminResponse(
            cards=DashboardAdminCardsOut(
                total_coletas=0,
                total_entradas=0,
                total_saidas=0,
                receita_admin=Decimal("0"),
                owners_ativos=0,
            ),
            volume_por_owner=[],
            receita_por_owner=[],
            performance_por_owner=[],
            owners=[
                {"id_owner": o.id_owner, "username": o.username, "sub_base": o.sub_base}
                for o in db.scalars(
                    select(Owner).where(
                        Owner.ativo.is_(True),
                        Owner.teste.is_(False),
                    )
                ).all()
            ],
        )

    rows_coletas = db.execute(
        select(Coleta.sub_base, func.count())
        .where(
            Coleta.sub_base.in_(sub_bases),
            Coleta.timestamp >= dt_min,
            Coleta.timestamp <= dt_max,
            (Coleta.shopee != 0)
            | (Coleta.mercado_livre != 0)
            | (Coleta.avulso != 0)
            | (Coleta.valor_total != 0),
        )
        .group_by(Coleta.sub_base)
    ).all()
    coleta_por_sb = {sb: int(qtd) for sb, qtd in rows_coletas}
    total_coletas = sum(coleta_por_sb.values())

    rows_saidas = db.execute(
        select(Saida.sub_base, func.count())
        .where(
            Saida.sub_base.in_(sub_bases),
            Saida.data >= data_inicio,
            Saida.data <= data_fim,
            Saida.codigo.isnot(None),
            func.lower(Saida.status).in_(STATUS_SAIDAS_VALIDOS),
        )
        .group_by(Saida.sub_base)
    ).all()
    saida_por_sb = {sb: int(qtd) for sb, qtd in rows_saidas}
    total_saidas = sum(saida_por_sb.values())

    start_hist, end_hist = _bounds_periodo_operacional(data_inicio, data_fim)
    entradas_ops = buscar_ids_entrada_periodo(
        db, sub_bases, start_hist, end_hist, somente_sem_coleta=False
    )
    cobranca_por_sb = carregar_cobranca_admin(
        db,
        sub_bases,
        data_inicio=data_inicio,
        data_fim=data_fim,
        dt_min=dt_min,
        dt_max=dt_max,
        start_hist=start_hist,
        end_hist=end_hist,
    )

    owner_map = {o.sub_base: o for o in owners}
    owners_ativos = len([s for s in sub_bases if owner_map.get(s) and owner_map[s].ativo])

    entrada_por_sb: Dict[str, int] = {}
    for _id, sb in entradas_ops:
        entrada_por_sb[sb] = entrada_por_sb.get(sb, 0) + 1
    cob_por_sb: Dict[str, Decimal] = {}
    for sb in sub_bases:
        cob = cobranca_por_sb.get(sb)
        base_n = cob.base_cobranca if cob else 0
        cob_por_sb[sb] = receita_admin_owner(valor_owner(owner_map.get(sb)), base_n)

    receita_admin_total = sum(cob_por_sb.values(), start=Decimal("0")).quantize(Decimal("0.01"))
    total_entradas = len(entradas_ops)

    volume_por_owner = [
        DashboardAdminVolumeOwnerOut(
            sub_base=sb,
            coletas=coleta_por_sb.get(sb, 0),
            entradas=entrada_por_sb.get(sb, 0),
            saidas=saida_por_sb.get(sb, 0),
            receita=cob_por_sb.get(sb, Decimal("0")),
        )
        for sb in sub_bases
    ]

    receita_por_owner = sorted(
        [DashboardAdminReceitaOwnerOut(
            sub_base=sb,
            receita=cob_por_sb.get(sb, Decimal("0")),
            pct=round(float(cob_por_sb.get(sb, 0) / receita_admin_total * 100), 1) if receita_admin_total else 0.0,
        ) for sb in sub_bases],
        key=lambda x: -float(x.receita),
    )[:5]

    performance_por_owner = []
    for sb in sub_bases:
        o = owner_map.get(sb)
        cob = cobranca_por_sb.get(sb)
        n_coleta = cob.cobranca_coleta if cob else 0
        n_entrada = cob.cobranca_entrada if cob else 0
        n_saida = cob.cobranca_saida if cob else 0
        performance_por_owner.append(DashboardAdminPerformanceOwnerOut(
            sub_base=sb,
            tipo=tipo_operacao_owner(
                bool(o.ignorar_coleta) if o else False,
                bool(getattr(o, "entrada_obrigatoria_habilitada", False)) if o else False,
            ),
            coletas=coleta_por_sb.get(sb, 0),
            entradas=entrada_por_sb.get(sb, 0),
            saidas=saida_por_sb.get(sb, 0),
            base_cobranca=cob.base_cobranca if cob else 0,
            cobranca_coleta=n_coleta,
            cobranca_entrada=n_entrada,
            cobranca_saida=n_saida,
            base_cobranca_detalhe=detalhe_base_cobranca(n_coleta, n_entrada, n_saida),
            receita_admin=cob_por_sb.get(sb, Decimal("0")),
        ))

    owners_list = [
        {"id_owner": o.id_owner, "username": o.username or "", "sub_base": o.sub_base or ""}
        for o in db.scalars(
            select(Owner).where(
                Owner.ativo.is_(True),
                Owner.teste.is_(False),
            )
        ).all()
    ]

    return DashboardAdminResponse(
        cards=DashboardAdminCardsOut(
            total_coletas=total_coletas,
            total_entradas=total_entradas,
            total_saidas=total_saidas,
            receita_admin=receita_admin_total,
            owners_ativos=owners_ativos,
        ),
        volume_por_owner=volume_por_owner,
        receita_por_owner=receita_por_owner,
        performance_por_owner=performance_por_owner,
        owners=owners_list,
    )
