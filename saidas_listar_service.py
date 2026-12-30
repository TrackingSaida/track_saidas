"""Helper interno da listagem de Registros (GET /saidas/listar).

Objetivos:
- filtrar data operacional, ordenar, agregar e paginar no PostgreSQL;
- hidratar histórico/nomes apenas dos IDs da página;
- preservar semântica operacional e isolamento por sub_base.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from baixa_plataforma_pure import rotulo_evento_payload
from saida_operacional_pure import (
    EVENTOS_ATRIBUICAO_VALIDOS,
    EVENTOS_INVALIDANTES,
    EVENTOS_UI_ULTIMA_ACAO,
    SaidaOperacionalContext,
    deve_excluir_saida_operacional,
    eh_reatribuicao_real,
    evento_tecnico_nao_substitui_acao,
    normalizar_evento_atribuicao,
    rotulo_acao_evento,
    rotulo_acao_ocorrencia_com_motivo,
    timestamp_dia_consulta_listagem,
    timestamp_operacional_saida,
)

# SQLAlchemy / models são importados sob demanda nas rotinas de banco
# para permitir testes unitários da lógica pura sem dependências instaladas.

MAX_LISTAR_LIMIT = 500
MAX_IDS_POR_LOTE = 250
MAX_IDS_MOTOBOY = 5000

CRITERIO_DATA_OPERACIONAL = "operacional"
CRITERIO_DATA_ENTRADA = "entrada"
CRITERIO_DATA_LEITURA = "leitura"
CRITERIOS_DATA_VALIDOS = frozenset(
    {CRITERIO_DATA_OPERACIONAL, CRITERIO_DATA_ENTRADA, CRITERIO_DATA_LEITURA}
)


def normalizar_criterio_data(value: Optional[str]) -> str:
    """Retorna criterio_data canônico; ValueError se inválido."""
    raw = (value or "").strip().lower()
    if not raw:
        return CRITERIO_DATA_OPERACIONAL
    if raw not in CRITERIOS_DATA_VALIDOS:
        raise ValueError(
            f"criterio_data inválido: {value!r}. Use 'operacional', 'entrada' ou 'leitura'."
        )
    return raw


def timestamp_dentro_do_periodo(
    ts: Optional[datetime],
    de: Optional[date],
    ate: Optional[date],
) -> bool:
    """True quando o timestamp da saída está na janela [de 00:00, ate+1 00:00)."""
    if ts is None:
        return False
    if de is not None and ts < datetime.combine(de, datetime.min.time()):
        return False
    if ate is not None and ts >= datetime.combine(ate + timedelta(days=1), datetime.min.time()):
        return False
    return True


@dataclass
class SaidaListRow:
    id_saida: int
    timestamp: datetime
    sub_base: Optional[str]
    username: Optional[str]
    entregador: Optional[str]
    entregador_id: Optional[int]
    motoboy_id: Optional[int]
    codigo: Optional[str]
    servico: Optional[str]
    status: Optional[str]
    base: Optional[str]
    is_grande: bool
    categoria_g_id: Optional[int] = None
    data: Optional[date] = None
    repasse_base_id: Optional[int] = None


def clamp_listar_limit(limit: Optional[int], cap: int = MAX_LISTAR_LIMIT) -> Optional[int]:
    if limit is None:
        return None
    value = int(limit)
    if value < 0:
        return 0
    cap_val = int(cap) if cap is not None else MAX_LISTAR_LIMIT
    if cap_val < 0:
        cap_val = 0
    return min(value, cap_val)


def _norm_text(value: Optional[str]) -> str:
    import unicodedata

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


def _status_group_aliases(token: str) -> List[str]:
    key = _norm_text(token).replace("_", " ").replace("-", " ")
    key = " ".join(key.split())
    # Situação de consulta "Saiu para entrega" inclui SAIU e EM_ROTA (tracking/rota iniciada).
    _saiu_consulta = [
        "saiu",
        "saiu para entrega",
        "saiu pra entrega",
        "saiu_pra_entrega",
        "saiu_para_entrega",
        "em rota",
        "em_rota",
    ]
    groups = {
        "saiu": list(_saiu_consulta),
        "saiu para entrega": list(_saiu_consulta),
        # Legado: filtro "Em rota" como Situação passa a equivaler à mesma consulta unificada.
        "em rota": list(_saiu_consulta),
        "entregue": ["entregue"],
        "ausente": ["ausente"],
        "coletado": ["coletado"],
        "nao coletado": ["nao coletado", "não coletado"],
        "cancelado": ["cancelado", "cancelados"],
        "encerrado": [
            "encerrado",
            "encerrado_sistema",
            "encerrado sistema",
            "encerrado pelo sistema",
            "encerrado_pelo_sistema",
        ],
        "encerrado sistema": [
            "encerrado",
            "encerrado_sistema",
            "encerrado sistema",
            "encerrado pelo sistema",
            "encerrado_pelo_sistema",
        ],
        "encerrado pelo sistema": [
            "encerrado",
            "encerrado_sistema",
            "encerrado sistema",
            "encerrado pelo sistema",
            "encerrado_pelo_sistema",
        ],
        "na base": ["na base", "na_base"],
        # Alias do card "Ainda na base": entrada sem saída + coletado sem saída
        "ainda na base": ["na base", "na_base", "coletado"],
        "etiquetado": ["etiquetado"],
        "etiqueta gerada": ["etiquetado"],
        "enviado sub base": ["enviado_sub_base", "enviado sub base", "ENVIADO_SUB_BASE"],
        "enviado a sub base": ["enviado_sub_base", "enviado sub base"],
        "enviado para base": ["enviado_para_base", "enviado para base", "ENVIADO_PARA_BASE"],
        "enviado para a base": ["enviado_para_base", "enviado para a base"],
        "recebido transportadora": ["recebido_transportadora", "recebido transportadora", "RECEBIDO_TRANSPORTADORA"],
        "recebido da transportadora": ["recebido_transportadora", "recebido transportadora"],
    }
    normalized = list(groups.get(key, [key]))
    # Sempre incluir variantes com espaço e underscore (DB usa NA_BASE → na_base).
    out: set[str] = set()
    for v in normalized:
        v_norm = " ".join(_norm_text(v).replace("_", " ").replace("-", " ").split())
        if not v_norm:
            continue
        out.add(v_norm)
        out.add(v_norm.replace(" ", "_"))
    return sorted(out)


def _servico_text_expr(expr):
    from sqlalchemy import func

    return func.coalesce(func.unaccent(func.lower(expr)), "")


def _servico_is_shopee_expr(expr):
    return _servico_text_expr(expr).like("%shopee%")


def _servico_is_mercado_expr(expr):
    srv = _servico_text_expr(expr)
    return srv.like("%mercado%") | srv.like("%flex%") | srv.like("%ml%")


def _chunked(values: Sequence[int], chunk_size: int) -> Iterable[Sequence[int]]:
    if chunk_size <= 0:
        raise ValueError("chunk_size deve ser maior que zero")
    for i in range(0, len(values), chunk_size):
        yield values[i : i + chunk_size]


def _acao_equivalente(evento_norm: str) -> str:
    from saida_operacional_pure import resolver_chave_acao

    return resolver_chave_acao(evento_norm) or ""


def _payload_dict(raw: Any) -> Dict[str, Any]:
    text = (raw or "").strip() if isinstance(raw, str) else ""
    if not text.startswith("{"):
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def build_operacional_ctx_from_historico_rows(
    saida_ids: Sequence[int],
    historicos: Sequence[Any],
    user_map: Optional[Dict[int, str]] = None,
) -> Dict[int, SaidaOperacionalContext]:
    """Constrói contexto operacional a partir de tuples/ORM de histórico (ordem ASC)."""
    ids = list(dict.fromkeys(int(i) for i in saida_ids if i is not None))
    if not ids:
        return {}

    user_map = user_map or {}
    estado_por_saida: Dict[int, Dict[str, object]] = {}

    for h in historicos:
        sid = int(getattr(h, "id_saida"))
        evento = ((getattr(h, "evento", None) or "").strip().lower())
        estado = estado_por_saida.setdefault(
            sid,
            {
                "ultimo": None,
                "op": None,
                "removido_ativo": False,
                "teve_reatribuicao": False,
            },
        )
        if evento_tecnico_nao_substitui_acao(evento):
            continue
        estado["ultimo"] = h
        if evento in EVENTOS_INVALIDANTES:
            estado["op"] = None
            estado["removido_ativo"] = True
            estado["teve_reatribuicao"] = False
            continue
        motoboy_ant = getattr(h, "motoboy_id_anterior", None)
        if eh_reatribuicao_real(evento, motoboy_ant):
            estado["teve_reatribuicao"] = True
        if evento in EVENTOS_ATRIBUICAO_VALIDOS:
            estado["op"] = h
            estado["removido_ativo"] = False

    out: Dict[int, SaidaOperacionalContext] = {}
    for sid in ids:
        estado = estado_por_saida.get(sid)
        if not estado:
            out[sid] = SaidaOperacionalContext(
                id_saida=sid,
                ultimo_evento=None,
                ultimo_evento_ts=None,
                acao_label=None,
                executado_por="—",
                ultimo_ator_username=None,
                ultimo_ator_user_id=None,
                operacional_evento=None,
                operacional_ts=None,
                leitura_valida=False,
                removido_sem_inicio_ativo=False,
            )
            continue

        ultimo = estado.get("ultimo")
        op = estado.get("op")
        ultimo_evento = (getattr(ultimo, "evento", None) or None) if ultimo is not None else None
        ultimo_user_id = getattr(ultimo, "user_id", None) if ultimo is not None else None
        ultimo_user_id = int(ultimo_user_id) if ultimo_user_id is not None else None
        executado_por = "—"
        if ultimo_evento:
            if ultimo_user_id is not None:
                executado_por = user_map.get(ultimo_user_id) or "—"
            else:
                executado_por = "Sistema"
        op_evento = (getattr(op, "evento", None) or None) if op is not None else None
        op_user_id = getattr(op, "user_id", None) if op is not None else None
        op_user_id = int(op_user_id) if op_user_id is not None else None
        houve_reatribuicao = bool(estado.get("teve_reatribuicao", False))
        ultimo_motoboy_ant = (
            getattr(ultimo, "motoboy_id_anterior", None) if ultimo is not None else None
        )
        ultimo_evento_ui = normalizar_evento_atribuicao(
            ultimo_evento, motoboy_id_anterior=ultimo_motoboy_ant
        )

        payload = _payload_dict(getattr(ultimo, "payload", None)) if ultimo is not None else {}
        acao_label = rotulo_acao_ocorrencia_com_motivo(
            ultimo_evento,
            motivo_ocorrencia=str(payload.get("motivo_ocorrencia") or "").strip() or None,
            houve_reatribuicao=houve_reatribuicao,
            motoboy_id_anterior=ultimo_motoboy_ant,
        )
        rotulo_plataforma = rotulo_evento_payload((ultimo_evento or "").strip().lower(), payload)
        if rotulo_plataforma:
            acao_label = rotulo_plataforma
            if ultimo_user_id is None:
                executado_por = str(payload.get("plataforma") or "").strip() or executado_por

        out[sid] = SaidaOperacionalContext(
            id_saida=sid,
            ultimo_evento=ultimo_evento_ui or ultimo_evento,
            ultimo_evento_ts=getattr(ultimo, "timestamp", None) if ultimo is not None else None,
            acao_label=acao_label,
            executado_por=executado_por,
            ultimo_ator_username=user_map.get(op_user_id) if op_user_id is not None else None,
            ultimo_ator_user_id=op_user_id,
            operacional_evento=op_evento,
            operacional_ts=getattr(op, "timestamp", None) if op is not None else None,
            leitura_valida=op is not None,
            removido_sem_inicio_ativo=bool(estado.get("removido_ativo", False)),
        )
    return out


def filtrar_ordenar_agregar_listagem(
    rows: Sequence[SaidaListRow],
    ctx_map: Dict[int, SaidaOperacionalContext],
    *,
    de: Optional[date],
    ate: Optional[date],
    entregador_filter_norm: str = "",
    executor_nome_map: Optional[Dict[int, Optional[str]]] = None,
    acao_tokens: Optional[List[str]] = None,
    limit: Optional[int] = None,
    offset: int = 0,
    criterio_data: Optional[str] = CRITERIO_DATA_OPERACIONAL,
) -> Tuple[List[SaidaListRow], Dict[str, int], Dict[int, SaidaOperacionalContext]]:
    """Aplica filtro operacional, entregador/ação, ordenação determinística, totais e slice."""
    executor_nome_map = executor_nome_map or {}
    criterio = normalizar_criterio_data(criterio_data)
    filtradas: List[SaidaListRow] = []

    for row in rows:
        ctx = ctx_map.get(int(row.id_saida))
        if deve_excluir_saida_operacional(ctx):
            continue
        if criterio == CRITERIO_DATA_ENTRADA:
            dia = row.data
            if dia is None and row.timestamp is not None:
                dia = row.timestamp.date()
            if dia is None:
                continue
        elif criterio == CRITERIO_DATA_LEITURA:
            # Mesmo recorte do fechamento: timestamp no período e dia da leitura.
            if not timestamp_dentro_do_periodo(row.timestamp, de, ate):
                continue
            ts = timestamp_operacional_saida(ctx, row.timestamp)
            if ts is None:
                continue
            dia = ts.date()
        else:
            # Dia da consulta: última ação (entrega à 00:00), não a leitura.
            ts = timestamp_dia_consulta_listagem(ctx, row.timestamp)
            if ts is None:
                continue
            dia = ts.date()
        if de is not None and dia < de:
            continue
        if ate is not None and dia > ate:
            continue
        filtradas.append(row)

    if entregador_filter_norm:
        filtradas = [
            r
            for r in filtradas
            if _norm_text(executor_nome_map.get(int(r.id_saida)) or r.entregador) == entregador_filter_norm
        ]

    if acao_tokens:
        allowed_eventos = set()
        allowed_labels = set()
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

        next_rows: List[SaidaListRow] = []
        for r in filtradas:
            ctx = ctx_map.get(r.id_saida)
            if ctx is None:
                continue
            if _norm_text(_acao_equivalente(ctx.ultimo_evento or "")).replace("_", " ") in allowed_labels:
                next_rows.append(r)
                continue
            if _norm_text(ctx.acao_label or "") in allowed_labels:
                next_rows.append(r)
                continue
            if _acao_equivalente(ctx.ultimo_evento or "") in allowed_eventos:
                next_rows.append(r)
        filtradas = next_rows

    def _sort_key(r: SaidaListRow):
        ctx = ctx_map.get(r.id_saida)
        # Prioriza horário da última ação (coluna da UI), não o ts de atribuição.
        if ctx and ctx.ultimo_evento_ts:
            op_ts = ctx.ultimo_evento_ts
        elif ctx and ctx.operacional_ts:
            op_ts = ctx.operacional_ts
        else:
            op_ts = r.timestamp
        return (op_ts or r.timestamp, int(r.id_saida))

    filtradas.sort(key=_sort_key, reverse=True)

    sum_shopee = 0
    sum_mercado = 0
    sum_avulso = 0
    for r in filtradas:
        srv = (r.servico or "").strip().lower()
        if ("shopee" in srv) or ("spx" in srv):
            sum_shopee += 1
        elif (
            ("mercado livre" in srv)
            or ("mercado_livre" in srv)
            or ("mercadolivre" in srv)
            or (" ml" in f" {srv}")
            or ("flex" in srv)
        ):
            sum_mercado += 1
        else:
            sum_avulso += 1

    totals = {
        "total": len(filtradas),
        "sumShopee": sum_shopee,
        "sumMercado": sum_mercado,
        "sumAvulso": sum_avulso,
    }

    start_idx = max(0, int(offset or 0))
    if limit is not None:
        end_idx = start_idx + max(0, int(limit))
        page = filtradas[start_idx:end_idx]
    else:
        page = filtradas[start_idx:]

    return page, totals, ctx_map


def _load_historico_tuples(db, ids: Sequence[int]) -> List[Any]:
    from sqlalchemy import select

    from db_utils import run_db_query_with_retry
    from models import SaidaHistorico

    if not ids:
        return []
    eventos_filtro = tuple(EVENTOS_ATRIBUICAO_VALIDOS | EVENTOS_INVALIDANTES | EVENTOS_UI_ULTIMA_ACAO)
    historicos: List[Any] = []
    for ids_lote in _chunked(list(ids), MAX_IDS_POR_LOTE):
        rows_lote = run_db_query_with_retry(
            db,
            lambda ids_lote=ids_lote: db.execute(
                select(
                    SaidaHistorico.id,
                    SaidaHistorico.id_saida,
                    SaidaHistorico.evento,
                    SaidaHistorico.timestamp,
                    SaidaHistorico.user_id,
                    SaidaHistorico.motoboy_id_anterior,
                    SaidaHistorico.motoboy_id_novo,
                    SaidaHistorico.payload,
                )
                .where(
                    SaidaHistorico.id_saida.in_(ids_lote),
                    SaidaHistorico.evento.in_(eventos_filtro),
                )
                .order_by(
                    SaidaHistorico.id_saida.asc(),
                    SaidaHistorico.timestamp.asc(),
                    SaidaHistorico.id.asc(),
                )
            ).all(),
        )
        historicos.extend(rows_lote)
    return historicos


def _load_user_map(db, user_ids: Sequence[int]) -> Dict[int, str]:
    """Mapa user_id → Nome + sobrenome (fallback: username)."""
    from sqlalchemy import select

    from db_utils import run_db_query_with_retry
    from models import User
    from name_normalizer import format_person_full_name

    if not user_ids:
        return {}
    rows_user = []
    for user_ids_lote in _chunked(sorted(set(int(u) for u in user_ids)), MAX_IDS_POR_LOTE):
        rows_lote = run_db_query_with_retry(
            db,
            lambda user_ids_lote=user_ids_lote: db.execute(
                select(User.id, User.nome, User.sobrenome, User.username).where(
                    User.id.in_(user_ids_lote)
                )
            ).all(),
        )
        rows_user.extend(rows_lote)
    out: Dict[int, str] = {}
    for uid, nome, sobrenome, uname in rows_user:
        out[int(uid)] = format_person_full_name(
            nome, sobrenome, username=uname, fallback=uname or ""
        )
    return out


def _load_motoboy_nome_map(db, motoboy_ids: Sequence[int]) -> Dict[int, str]:
    from sqlalchemy import select

    from db_utils import run_db_query_with_retry
    from models import Motoboy, User

    if not motoboy_ids:
        return {}
    rows_motoboy = []
    for lote in _chunked(sorted(set(int(m) for m in motoboy_ids)), MAX_IDS_MOTOBOY):
        rows_lote = run_db_query_with_retry(
            db,
            lambda lote=lote: db.execute(
                select(Motoboy.id_motoboy, Motoboy.user_id).where(Motoboy.id_motoboy.in_(lote))
            ).all(),
        )
        rows_motoboy.extend(rows_lote)
    motoboy_user_map = {
        int(mid): (int(uid) if uid is not None else None) for mid, uid in rows_motoboy
    }
    user_ids = sorted({uid for uid in motoboy_user_map.values() if uid is not None})
    user_map: Dict[int, tuple] = {}
    if user_ids:
        rows_user = []
        for lote in _chunked(user_ids, MAX_IDS_MOTOBOY):
            rows_lote = run_db_query_with_retry(
                db,
                lambda lote=lote: db.execute(
                    select(User.id, User.nome, User.sobrenome, User.username).where(User.id.in_(lote))
                ).all(),
            )
            rows_user.extend(rows_lote)
        user_map = {
            int(uid): ((nome or ""), (sobrenome or ""), (username or ""))
            for uid, nome, sobrenome, username in rows_user
        }

    out: Dict[int, str] = {}
    for mid, uid in motoboy_user_map.items():
        if uid is None:
            out[mid] = f"Motoboy {mid}"
            continue
        nome, sobrenome, username_val = user_map.get(uid, ("", "", ""))
        from motoboy_nome_utils import format_motoboy_nome_parts
        out[mid] = format_motoboy_nome_parts(
            nome, sobrenome, username_val, motoboy_id=mid
        )
    return out


def _localizar_avulso_variants(term: str) -> List[str]:
    """Variantes de busca livre (CEP/telefone com/sem máscara), sem duplicar."""
    from avulso_campos_service import _variantes_termo_livre

    raw = (term or "").strip()
    if not raw:
        return []
    out: List[str] = []
    for v in _variantes_termo_livre(raw):
        if v and v not in out:
            out.append(v)
    return out


def _sql_localizar_avulso_exists(variants: Sequence[str], params: Dict[str, Any]) -> str:
    """EXISTS em avulso_campo_valor restrito ao sub_base (contém + unaccent)."""
    if not variants:
        return ""
    likes = []
    for i, v in enumerate(variants):
        key = f"localizar_avulso_{i}"
        params[key] = f"%{v}%"
        likes.append(
            "unaccent(lower(coalesce(acv.valor_texto, ''))) "
            f"ILIKE unaccent(lower(:{key}))"
        )
    return f"""EXISTS (
              SELECT 1
              FROM avulso_campo_valor acv
              JOIN avulso_campo_config acc ON acc.id = acv.campo_config_id
              WHERE acv.id_saida = s.id_saida
                AND acc.sub_base = :sub_base
                AND ({' OR '.join(likes)})
            )"""


def _orm_localizar_avulso_exists(sub_base: str, variants: Sequence[str]):
    from sqlalchemy import exists, func, or_, select

    from models import AvulsoCampoConfig, AvulsoCampoValor, Saida

    if not variants:
        return None
    conds = [
        func.unaccent(func.lower(func.coalesce(AvulsoCampoValor.valor_texto, ""))).ilike(
            func.unaccent(func.lower(f"%{v}%"))
        )
        for v in variants
    ]
    return exists(
        select(1)
        .select_from(AvulsoCampoValor)
        .join(AvulsoCampoConfig, AvulsoCampoValor.campo_config_id == AvulsoCampoConfig.id)
        .where(
            AvulsoCampoValor.id_saida == Saida.id_saida,
            AvulsoCampoConfig.sub_base == sub_base,
            or_(*conds),
        )
    )


# Pack ID / número da venda do ML (16 dígitos hoje); teto de 18 cabe em BIGINT.
_ML_ID_MIN_DIGITOS = 10
_ML_ID_MAX_DIGITOS = 18


def _localizar_ml_id(term: str) -> Optional[int]:
    """Pack ID ou order ID do ML digitado no localizar (aceita espaços, pontos e hífens)."""
    raw = (term or "").strip()
    if not raw:
        return None
    compacto = "".join(ch for ch in raw if ch not in " .-")
    if not compacto.isdigit():
        return None
    if not (_ML_ID_MIN_DIGITOS <= len(compacto) <= _ML_ID_MAX_DIGITOS):
        return None
    return int(compacto)


def _sql_localizar_ml_id(term: str, params: Dict[str, Any]) -> str:
    ml_id = _localizar_ml_id(term)
    if ml_id is None:
        return ""
    params["localizar_ml_id"] = ml_id
    return "(s.ml_pack_id = :localizar_ml_id OR s.ml_order_id = :localizar_ml_id)"


def _orm_localizar_ml_id(term: str):
    from sqlalchemy import or_

    from models import Saida

    ml_id = _localizar_ml_id(term)
    if ml_id is None:
        return None
    return or_(Saida.ml_pack_id == ml_id, Saida.ml_order_id == ml_id)


# Dados do destinatário/comprador em saidas_detail pesquisáveis no localizar.
_DETAIL_COLUNAS_TEXTO = (
    "dest_nome",
    "dest_rua",
    "dest_bairro",
    "dest_cidade",
    "dest_complemento",
    "endereco_formatado",
)
_DETAIL_COLUNAS_DIGITOS = ("dest_cep", "dest_contato")


def _localizar_detail_termos(term: str, variants: Sequence[str]) -> Tuple[str, List[str]]:
    """(termo para colunas de texto, variantes numéricas ≥5 dígitos para CEP/telefone)."""
    raw = (term or "").strip()
    numericas = [
        v for v in variants
        if v and v != raw and sum(ch.isdigit() for ch in v) >= 5
    ]
    if raw and sum(ch.isdigit() for ch in raw) >= 5 and raw not in numericas:
        numericas.insert(0, raw)
    return raw, numericas


def _sql_localizar_detail_exists(term: str, variants: Sequence[str], params: Dict[str, Any]) -> str:
    """EXISTS em saidas_detail (destinatário) da própria saída; sub_base vem da consulta externa."""
    raw, numericas = _localizar_detail_termos(term, variants)
    if not raw:
        return ""
    params["localizar_detail_q"] = f"%{raw}%"
    conds = [
        f"unaccent(lower(coalesce(sd.{col}, ''))) ILIKE unaccent(lower(:localizar_detail_q))"
        for col in _DETAIL_COLUNAS_TEXTO
    ]
    for i, v in enumerate(numericas):
        key = f"localizar_detail_num_{i}"
        params[key] = f"%{v}%"
        conds.extend(f"coalesce(sd.{col}, '') ILIKE :{key}" for col in _DETAIL_COLUNAS_DIGITOS)
    return f"""EXISTS (
              SELECT 1
              FROM saidas_detail sd
              WHERE sd.id_saida = s.id_saida
                AND ({' OR '.join(conds)})
            )"""


def _orm_localizar_detail_exists(term: str, variants: Sequence[str]):
    from sqlalchemy import exists, func, or_, select

    from models import Saida, SaidaDetail

    raw, numericas = _localizar_detail_termos(term, variants)
    if not raw:
        return None
    q = f"%{raw}%"
    conds = [
        func.unaccent(func.lower(func.coalesce(getattr(SaidaDetail, col), ""))).ilike(
            func.unaccent(func.lower(q))
        )
        for col in _DETAIL_COLUNAS_TEXTO
    ]
    for v in numericas:
        conds.extend(
            func.coalesce(getattr(SaidaDetail, col), "").ilike(f"%{v}%")
            for col in _DETAIL_COLUNAS_DIGITOS
        )
    return exists(
        select(1)
        .select_from(SaidaDetail)
        .where(SaidaDetail.id_saida == Saida.id_saida, or_(*conds))
    )


def _build_candidate_stmt(
    sub_base: str,
    de: Optional[date],
    ate: Optional[date],
    base: Optional[str],
    status_: Optional[List[str]],
    servico: Optional[List[str]],
    somente_g: Optional[bool],
    codigo: Optional[str],
    codigo_exato: bool,
    localizar: Optional[str],
):
    from sqlalchemy import exists, func, or_, select

    from models import Saida, SaidaHistorico

    stmt = select(
        Saida.id_saida,
        Saida.timestamp,
        Saida.sub_base,
        Saida.username,
        Saida.entregador,
        Saida.entregador_id,
        Saida.motoboy_id,
        Saida.repasse_base_id,
        Saida.codigo,
        Saida.servico,
        Saida.status,
        Saida.base,
        Saida.is_grande,
    ).where(Saida.sub_base == sub_base)

    dt_inicio = datetime.combine(de, datetime.min.time()) if de is not None else None
    dt_fim_exclusivo = (
        datetime.combine(ate + timedelta(days=1), datetime.min.time()) if ate is not None else None
    )
    eventos_operacionais = tuple(EVENTOS_ATRIBUICAO_VALIDOS)

    if de is not None:
        if dt_fim_exclusivo is not None:
            subq_hist_periodo = select(1).where(
                SaidaHistorico.id_saida == Saida.id_saida,
                SaidaHistorico.evento.in_(eventos_operacionais),
                SaidaHistorico.timestamp >= dt_inicio,
                SaidaHistorico.timestamp < dt_fim_exclusivo,
            )
            stmt = stmt.where(
                ((Saida.timestamp >= dt_inicio) & (Saida.timestamp < dt_fim_exclusivo))
                | exists(subq_hist_periodo)
            )
        else:
            stmt = stmt.where(
                (Saida.timestamp >= dt_inicio)
                | exists(
                    select(1).where(
                        SaidaHistorico.id_saida == Saida.id_saida,
                        SaidaHistorico.evento.in_(eventos_operacionais),
                        SaidaHistorico.timestamp >= dt_inicio,
                    )
                )
            )
    elif ate is not None:
        subq_hist_ate = select(1).where(
            SaidaHistorico.id_saida == Saida.id_saida,
            SaidaHistorico.evento.in_(eventos_operacionais),
            SaidaHistorico.timestamp < dt_fim_exclusivo,
        )
        stmt = stmt.where((Saida.timestamp < dt_fim_exclusivo) | exists(subq_hist_ate))

    if base and base.strip() and base.lower() != "(todas)":
        base_norm = base.strip().lower()
        stmt = stmt.where(func.unaccent(func.lower(Saida.base)) == func.unaccent(base_norm))

    status_tokens_raw = [
        t for t in _parse_multi_values(status_) if _norm_text(t) not in {"", "(todos)", "todos", "all"}
    ]
    status_aliases = sorted(
        {alias for token in status_tokens_raw for alias in _status_group_aliases(token)}
    )
    if status_aliases:
        conds_status = [
            func.replace(func.unaccent(func.lower(Saida.status)), "_", " ")
            == func.replace(func.unaccent(alias), "_", " ")
            for alias in status_aliases
        ]
        stmt = stmt.where(or_(*conds_status))

    servico_tokens = [
        _norm_text(t)
        for t in _parse_multi_values(servico)
        if _norm_text(t) not in {"", "(todos)", "todos", "all"}
    ]
    if servico_tokens:
        conds_srv = []
        for srv_norm in servico_tokens:
            if srv_norm == "shopee":
                conds_srv.append(_servico_is_shopee_expr(Saida.servico))
            elif srv_norm in ("mercado livre", "mercadolivre", "mercado_livre", "mercado", "ml", "flex"):
                conds_srv.append(_servico_is_mercado_expr(Saida.servico))
            elif srv_norm == "avulso":
                conds_srv.append((~_servico_is_shopee_expr(Saida.servico)) & (~_servico_is_mercado_expr(Saida.servico)))
            else:
                conds_srv.append(func.unaccent(func.lower(Saida.servico)) == func.unaccent(srv_norm))
        if conds_srv:
            stmt = stmt.where(or_(*conds_srv))

    if somente_g:
        stmt = stmt.where(Saida.is_grande.is_(True))

    if codigo and codigo.strip():
        codigo_trim = codigo.strip().upper()
        if codigo_exato:
            stmt = stmt.where(Saida.codigo == codigo_trim)
        else:
            stmt = stmt.where(or_(Saida.codigo == codigo_trim, Saida.codigo.ilike(f"{codigo_trim}%")))
    elif localizar and localizar.strip():
        q = f"%{localizar.strip()}%"
        variants = _localizar_avulso_variants(localizar)
        from sqlalchemy import func

        def _ua_ilike(col):
            return func.unaccent(func.lower(func.coalesce(col, ""))).ilike(
                func.unaccent(func.lower(q))
            )

        from sqlalchemy import exists
        from models import BasePreco

        or_conds = [
            _ua_ilike(Saida.base),
            _ua_ilike(Saida.username),
            _ua_ilike(Saida.entregador),
            Saida.codigo.ilike(q),
            _ua_ilike(Saida.servico),
            _ua_ilike(Saida.status),
            exists().where(
                BasePreco.id_base == Saida.repasse_base_id,
                _ua_ilike(BasePreco.base),
            ),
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

    return stmt


def _eventos_from_acao_tokens(acao_tokens: Sequence[str]) -> List[str]:
    """Expande tokens de ação (rótulo ou chave) para eventos de histórico."""
    from saida_operacional_pure import ROTULOS_ACAO

    label_to_keys: Dict[str, List[str]] = {}
    for key, label in ROTULOS_ACAO.items():
        label_to_keys.setdefault(_norm_text(label), []).append(key)

    out: List[str] = []
    for token in acao_tokens:
        token_norm = " ".join(_norm_text(token).split())
        token_key = token_norm.replace(" ", "_")
        if token_key in ROTULOS_ACAO:
            out.append(token_key)
        out.extend(label_to_keys.get(token_norm, []))
        if token_key in {"reatribuido", "reatribuido_em_rota"} or token_norm in {
            _norm_text(ROTULOS_ACAO.get("reatribuido") or ""),
            _norm_text(ROTULOS_ACAO.get("reatribuido_em_rota") or ""),
        }:
            out.extend(["assumir", "assumido", "reatribuicao", "reatribuido", "em_rota"])
        if token_key == "lido" or token_norm == "leu pedido":
            out.append("lido")
    # únicos preservando ordem
    return list(dict.fromkeys(e for e in out if e))


def _sql_servico_shopee(alias: str = "f") -> str:
    return f"(lower(coalesce({alias}.servico, '')) LIKE '%%shopee%%' OR lower(coalesce({alias}.servico, '')) LIKE '%%spx%%')"


def _sql_servico_mercado(alias: str = "f") -> str:
    return (
        f"("
        f"lower(coalesce({alias}.servico, '')) LIKE '%%mercado livre%%' "
        f"OR lower(coalesce({alias}.servico, '')) LIKE '%%mercado_livre%%' "
        f"OR lower(coalesce({alias}.servico, '')) LIKE '%%mercadolivre%%' "
        f"OR lower(' ' || coalesce({alias}.servico, '')) LIKE '%% ml%%' "
        f"OR lower(coalesce({alias}.servico, '')) LIKE '%%flex%%'"
        f")"
    )


# Cache in-process curto (por processo/instância Render). Chave sempre inclui sub_base.
_LISTAR_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_LISTAR_CACHE_TTL_SEC = 45.0
_LISTAR_CACHE_MAX = 80


def _listar_cache_key(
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
    limit: Optional[int],
    offset: int,
    categoria_g_id: Optional[int] = None,
    criterio_data: str = CRITERIO_DATA_OPERACIONAL,
) -> str:
    import json

    payload = {
        "sub_base": sub_base,
        "de": de.isoformat() if de else None,
        "ate": ate.isoformat() if ate else None,
        "criterio_data": criterio_data,
        "base": base,
        "entregador": entregador,
        "status": sorted(_parse_multi_values(status_)),
        "codigo": (codigo or "").strip().upper() or None,
        "servico": sorted(_parse_multi_values(servico)),
        "acao": sorted(_parse_multi_values(acao)),
        "localizar": (localizar or "").strip() or None,
        "somente_g": bool(somente_g),
        "categoria_g_id": categoria_g_id,
        "codigo_exato": bool(codigo_exato),
        "limit": limit,
        "offset": int(offset or 0),
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _listar_cache_get(key: str) -> Optional[Dict[str, Any]]:
    import copy
    import time

    entry = _LISTAR_CACHE.get(key)
    if not entry:
        return None
    ts, payload = entry
    if (time.monotonic() - ts) > _LISTAR_CACHE_TTL_SEC:
        _LISTAR_CACHE.pop(key, None)
        return None
    return copy.deepcopy(payload)


def _listar_cache_set(key: str, payload: Dict[str, Any]) -> None:
    import copy
    import time

    if len(_LISTAR_CACHE) >= _LISTAR_CACHE_MAX:
        # Remove entradas mais antigas
        oldest = sorted(_LISTAR_CACHE.items(), key=lambda kv: kv[1][0])[: max(1, _LISTAR_CACHE_MAX // 4)]
        for k, _ in oldest:
            _LISTAR_CACHE.pop(k, None)
    _LISTAR_CACHE[key] = (time.monotonic(), copy.deepcopy(payload))


def invalidate_listar_cache(sub_base: Optional[str] = None) -> None:
    """Invalida cache de listagem (toda a instância ou por sub_base)."""
    if not sub_base:
        _LISTAR_CACHE.clear()
        return
    prefix = f'"sub_base":"{sub_base}"'
    # chave JSON contém sub_base; remove entradas do tenant
    for key in list(_LISTAR_CACHE.keys()):
        if prefix in key or f'"sub_base": "{sub_base}"' in key:
            _LISTAR_CACHE.pop(key, None)
    # fallback: limpa tudo se formato mudar
    dead = []
    for key in _LISTAR_CACHE:
        if sub_base in key:
            dead.append(key)
    for key in dead:
        _LISTAR_CACHE.pop(key, None)


def listar_saidas_paginado(
    db,
    *,
    sub_base: str,
    de: Optional[date] = None,
    ate: Optional[date] = None,
    base: Optional[str] = None,
    entregador: Optional[str] = None,
    status_: Optional[List[str]] = None,
    codigo: Optional[str] = None,
    servico: Optional[List[str]] = None,
    acao: Optional[List[str]] = None,
    localizar: Optional[str] = None,
    somente_g: Optional[bool] = None,
    codigo_exato: bool = False,
    limit: Optional[int] = None,
    offset: int = 0,
    montar_item,
    categoria_g_id: Optional[int] = None,
    limit_cap: int = MAX_LISTAR_LIMIT,
    use_cache: bool = True,
    criterio_data: str = CRITERIO_DATA_OPERACIONAL,
) -> Dict[str, Any]:
    """Lista saídas com filtro operacional, totais e página resolvidos no SQL.

    Hidrata histórico/nomes apenas dos IDs da página (não do período inteiro).
    criterio_data: 'operacional' (padrão), 'entrada' (saidas.data) ou 'leitura' (dia do fechamento).
    """
    from sqlalchemy import bindparam, text

    from db_utils import run_db_query_with_retry

    criterio = normalizar_criterio_data(criterio_data)
    limit = clamp_listar_limit(limit, cap=limit_cap)
    offset = max(0, int(offset or 0))

    cache_key = _listar_cache_key(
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
        codigo_exato=codigo_exato,
        limit=limit,
        offset=offset,
        categoria_g_id=categoria_g_id,
        criterio_data=criterio,
    )
    cached = _listar_cache_get(cache_key) if use_cache else None
    if cached is not None:
        cached["_cache"] = "HIT"
        return cached

    # Eventos canônicos já são lowercase no banco — evitar lower()/trim() para usar índice.
    eventos_atr = sorted(EVENTOS_ATRIBUICAO_VALIDOS)
    eventos_inv = sorted(EVENTOS_INVALIDANTES)
    eventos_filtro = sorted(EVENTOS_ATRIBUICAO_VALIDOS | EVENTOS_INVALIDANTES | EVENTOS_UI_ULTIMA_ACAO)

    dt_inicio = datetime.combine(de, datetime.min.time()) if de is not None else None
    dt_fim_exclusivo = (
        datetime.combine(ate + timedelta(days=1), datetime.min.time()) if ate is not None else None
    )

    def _sql_acao_no_periodo() -> str:
        """Entrega ou ausência à meia-noite entra no dia da ação, não no da leitura."""
        if de is not None and ate is not None:
            janela_h = "h_ui.timestamp >= :dt_inicio AND h_ui.timestamp < :dt_fim_exclusivo"
            janela_e = "s.data_hora_entrega >= :dt_inicio AND s.data_hora_entrega < :dt_fim_exclusivo"
        elif de is not None:
            janela_h = "h_ui.timestamp >= :dt_inicio"
            janela_e = "s.data_hora_entrega >= :dt_inicio"
        else:
            janela_h = "h_ui.timestamp < :dt_fim_exclusivo"
            janela_e = "s.data_hora_entrega < :dt_fim_exclusivo"
        return f"""
              OR (
                s.data_hora_entrega IS NOT NULL
                AND {janela_e}
              )
              OR EXISTS (
                SELECT 1 FROM saida_historico h_ui
                WHERE h_ui.id_saida = s.id_saida
                  AND h_ui.evento IN :eventos_ui
                  AND {janela_h}
              )"""

    where_extra: List[str] = []
    params: Dict[str, Any] = {
        "sub_base": sub_base,
        "eventos_atr": eventos_atr,
        "eventos_inv": eventos_inv,
        "eventos_filtro": eventos_filtro,
        "de": de,
        "ate": ate,
        "dt_inicio": dt_inicio,
        "dt_fim_exclusivo": dt_fim_exclusivo,
        "eventos_ui": sorted(EVENTOS_UI_ULTIMA_ACAO),
        "limit": limit,
        "offset": offset,
    }

    usa_entrada = criterio == CRITERIO_DATA_ENTRADA
    usa_leitura = criterio == CRITERIO_DATA_LEITURA
    if usa_entrada:
        if de is not None and ate is not None:
            where_extra.append("s.data >= :de AND s.data <= :ate")
        elif de is not None:
            where_extra.append("s.data >= :de")
        elif ate is not None:
            where_extra.append("s.data <= :ate")
    elif usa_leitura:
        # Mesmo recorte inicial do fechamento: só o timestamp da saída no período.
        if de is not None and ate is not None:
            where_extra.append(
                "s.timestamp >= :dt_inicio AND s.timestamp < :dt_fim_exclusivo"
            )
        elif de is not None:
            where_extra.append("s.timestamp >= :dt_inicio")
        elif ate is not None:
            where_extra.append("s.timestamp < :dt_fim_exclusivo")
    elif de is not None and ate is not None:
        where_extra.append(
            f"""(
              (s.timestamp >= :dt_inicio AND s.timestamp < :dt_fim_exclusivo)
              OR EXISTS (
                SELECT 1 FROM saida_historico h0
                WHERE h0.id_saida = s.id_saida
                  AND h0.evento IN :eventos_atr
                  AND h0.timestamp >= :dt_inicio
                  AND h0.timestamp < :dt_fim_exclusivo
              )
              {_sql_acao_no_periodo()}
            )"""
        )
    elif de is not None:
        where_extra.append(
            f"""(
              s.timestamp >= :dt_inicio
              OR EXISTS (
                SELECT 1 FROM saida_historico h0
                WHERE h0.id_saida = s.id_saida
                  AND h0.evento IN :eventos_atr
                  AND h0.timestamp >= :dt_inicio
              )
              {_sql_acao_no_periodo()}
            )"""
        )
    elif ate is not None:
        where_extra.append(
            f"""(
              s.timestamp < :dt_fim_exclusivo
              OR EXISTS (
                SELECT 1 FROM saida_historico h0
                WHERE h0.id_saida = s.id_saida
                  AND h0.evento IN :eventos_atr
                  AND h0.timestamp < :dt_fim_exclusivo
              )
              {_sql_acao_no_periodo()}
            )"""
        )

    if base and base.strip() and base.lower() != "(todas)":
        where_extra.append("unaccent(lower(coalesce(s.base, ''))) = unaccent(lower(:base_filter))")
        params["base_filter"] = base.strip()

    status_tokens_raw = [
        t for t in _parse_multi_values(status_) if _norm_text(t) not in {"", "(todos)", "todos", "all"}
    ]
    status_aliases = sorted(
        {alias for token in status_tokens_raw for alias in _status_group_aliases(token)}
    )
    if status_aliases:
        placeholders = []
        for i, alias in enumerate(status_aliases):
            key = f"status_alias_{i}"
            params[key] = alias
            placeholders.append(
                f"replace(unaccent(lower(:{key})), '_', ' ')"
            )
        where_extra.append(
            "replace(unaccent(lower(coalesce(s.status, ''))), '_', ' ') "
            f"IN ({', '.join(placeholders)})"
        )

    servico_tokens = [
        _norm_text(t)
        for t in _parse_multi_values(servico)
        if _norm_text(t) not in {"", "(todos)", "todos", "all"}
    ]
    if servico_tokens:
        srv_conds = []
        for i, srv_norm in enumerate(servico_tokens):
            if srv_norm == "shopee":
                srv_conds.append(_sql_servico_shopee("s"))
            elif srv_norm in ("mercado livre", "mercadolivre", "mercado_livre", "mercado", "ml", "flex"):
                srv_conds.append(_sql_servico_mercado("s"))
            elif srv_norm == "avulso":
                srv_conds.append(f"(NOT {_sql_servico_shopee('s')} AND NOT {_sql_servico_mercado('s')})")
            else:
                key = f"servico_exact_{i}"
                params[key] = srv_norm
                srv_conds.append(f"unaccent(lower(coalesce(s.servico, ''))) = unaccent(lower(:{key}))")
        where_extra.append("(" + " OR ".join(srv_conds) + ")")

    if somente_g:
        where_extra.append("s.is_grande IS TRUE")
    if categoria_g_id is not None:
        params["categoria_g_id"] = int(categoria_g_id)
        where_extra.append("s.is_grande IS TRUE AND s.categoria_g_id = :categoria_g_id")

    if codigo and codigo.strip():
        params["codigo_trim"] = codigo.strip().upper()
        if codigo_exato:
            where_extra.append("s.codigo = :codigo_trim")
        else:
            where_extra.append("(s.codigo = :codigo_trim OR s.codigo ILIKE :codigo_prefix)")
            params["codigo_prefix"] = params["codigo_trim"] + "%"
    elif localizar and localizar.strip():
        variants = _localizar_avulso_variants(localizar)
        params["localizar_q"] = f"%{localizar.strip()}%"
        avulso_sql = _sql_localizar_avulso_exists(variants, params)
        detail_sql = _sql_localizar_detail_exists(localizar, variants, params)
        ml_id_sql = _sql_localizar_ml_id(localizar, params)
        parts = [
            "unaccent(lower(coalesce(s.base, ''))) ILIKE unaccent(lower(:localizar_q))",
            "unaccent(lower(coalesce(s.username, ''))) ILIKE unaccent(lower(:localizar_q))",
            "unaccent(lower(coalesce(s.entregador, ''))) ILIKE unaccent(lower(:localizar_q))",
            "s.codigo ILIKE :localizar_q",
            "unaccent(lower(coalesce(s.servico, ''))) ILIKE unaccent(lower(:localizar_q))",
            "unaccent(lower(coalesce(s.status, ''))) ILIKE unaccent(lower(:localizar_q))",
            """EXISTS (
              SELECT 1 FROM base br
              WHERE br.id_base = s.repasse_base_id
                AND unaccent(lower(coalesce(br.base, ''))) ILIKE unaccent(lower(:localizar_q))
            )""",
        ]
        if avulso_sql:
            parts.append(avulso_sql)
        if detail_sql:
            parts.append(detail_sql)
        if ml_id_sql:
            parts.append(ml_id_sql)
        where_extra.append("(" + " OR ".join(parts) + ")")

    entregador_filter_norm = ""
    if entregador and entregador.strip() and entregador.lower() != "(todos)":
        entregador_filter_norm = _norm_text(entregador)
        params["entregador_norm"] = entregador_filter_norm

    acao_tokens = [
        _norm_text(t).replace("_", " ")
        for t in _parse_multi_values(acao)
        if _norm_text(t) not in {"", "(todos)", "todos", "all"}
    ]
    acao_eventos = _eventos_from_acao_tokens(acao_tokens) if acao_tokens else []
    if acao_eventos:
        params["acao_eventos"] = acao_eventos

    where_sql = (" AND " + " AND ".join(where_extra)) if where_extra else ""

    if entregador_filter_norm:
        entregador_join = """
      LEFT JOIN motoboys mb ON mb.id_motoboy = c.motoboy_id
      LEFT JOIN users mu ON mu.id = mb.user_id
      LEFT JOIN base br ON br.id_base = c.repasse_base_id
        """
        entregador_sql = """
          AND unaccent(lower(trim(both FROM coalesce(
            NULLIF(trim(both FROM coalesce(mu.nome, '') || ' ' || coalesce(mu.sobrenome, '')), ''),
            NULLIF(trim(both FROM coalesce(mu.username, '')), ''),
            c.entregador,
            NULLIF(trim(both FROM coalesce(br.base, '')), ''),
            ''
          )))) = unaccent(lower(:entregador_norm))
        """
    else:
        entregador_join = ""
        entregador_sql = ""

    acao_sql = ""
    if acao_eventos:
        acao_sql = " AND coalesce(ops.ult_evento, '') IN :acao_eventos "

    # Evita bind de data NULL (pode zerar resultado em alguns drivers/planos).
    de_sql = ""
    ate_sql = ""
    if usa_entrada:
        # Dia de negócio da entrada/coleta (saidas.data), alinhado ao resumo de coletas.
        dia_filtro = "ops.data"
    elif usa_leitura:
        # Dia da leitura ou reatribuição, o mesmo do fechamento.
        dia_filtro = "ops.operacional_ts::date"
    else:
        # Dia da última ação (entrega à 00:00), não o dia da leitura.
        dia_filtro = "COALESCE(ops.ult_ts, ops.operacional_ts, ops.timestamp)::date"
    if de is not None:
        de_sql = f" AND ({dia_filtro}) >= :de "
    else:
        params.pop("de", None)
    if ate is not None:
        ate_sql = f" AND ({dia_filtro}) <= :ate "
    else:
        params.pop("ate", None)
    if usa_entrada or de is None:
        params.pop("dt_inicio", None)
    if usa_entrada or ate is None:
        params.pop("dt_fim_exclusivo", None)
    if usa_entrada:
        params.pop("eventos_ui", None)

    limit_sql = " LIMIT :limit " if limit is not None else ""
    offset_sql = " OFFSET :offset "

    sql = f"""
    WITH candidatos AS (
      SELECT
        s.id_saida, s.timestamp, s.data, s.sub_base, s.username, s.entregador,
        s.entregador_id, s.motoboy_id, s.repasse_base_id, s.codigo, s.servico, s.status, s.base, s.is_grande,
        s.categoria_g_id
      FROM saidas s
      WHERE s.sub_base = :sub_base
      {where_sql}
    ),
    hist AS (
      SELECT
        h.id,
        h.id_saida,
        h.evento,
        h.timestamp,
        h.user_id
      FROM saida_historico h
      INNER JOIN candidatos c ON c.id_saida = h.id_saida
      WHERE h.evento IN :eventos_filtro
    ),
    last_inv AS (
      SELECT DISTINCT ON (id_saida)
        id_saida, timestamp AS inv_ts, id AS inv_id
      FROM hist
      WHERE evento IN :eventos_inv
      ORDER BY id_saida, timestamp DESC, id DESC
    ),
    last_atr AS (
      SELECT DISTINCT ON (h.id_saida)
        h.id_saida,
        h.timestamp AS atr_ts,
        h.id AS atr_id,
        h.evento AS atr_evento,
        h.user_id AS atr_user_id
      FROM hist h
      LEFT JOIN last_inv li ON li.id_saida = h.id_saida
      WHERE h.evento IN :eventos_atr
        AND (
          li.id_saida IS NULL
          OR h.timestamp > li.inv_ts
          OR (h.timestamp = li.inv_ts AND h.id > li.inv_id)
        )
      ORDER BY h.id_saida, h.timestamp DESC, h.id DESC
    ),
    ultimo AS (
      SELECT DISTINCT ON (id_saida)
        id_saida,
        evento AS ult_evento,
        timestamp AS ult_ts,
        user_id AS ult_user_id
      FROM hist
      ORDER BY id_saida, timestamp DESC, id DESC
    ),
    ops AS (
      SELECT
        c.*,
        la.atr_ts,
        la.atr_evento,
        la.atr_user_id,
        u.ult_evento,
        u.ult_ts,
        u.ult_user_id,
        CASE WHEN li.id_saida IS NOT NULL AND la.id_saida IS NULL THEN TRUE ELSE FALSE END AS removido_ativo,
        COALESCE(la.atr_ts, u.ult_ts, c.timestamp) AS operacional_ts
      FROM candidatos c
      LEFT JOIN last_inv li ON li.id_saida = c.id_saida
      LEFT JOIN last_atr la ON la.id_saida = c.id_saida
      LEFT JOIN ultimo u ON u.id_saida = c.id_saida
      {entregador_join}
      WHERE TRUE
      {entregador_sql}
    ),
    filtradas AS (
      SELECT ops.*
      FROM ops
      WHERE ops.removido_ativo = FALSE
        AND ops.operacional_ts IS NOT NULL
        {de_sql}
        {ate_sql}
        {acao_sql}
    ),
    totals AS (
      SELECT
        COUNT(*)::int AS total,
        COUNT(*) FILTER (WHERE {_sql_servico_shopee('f')})::int AS sum_shopee,
        COUNT(*) FILTER (WHERE (NOT {_sql_servico_shopee('f')}) AND {_sql_servico_mercado('f')})::int AS sum_mercado,
        COUNT(*) FILTER (WHERE (NOT {_sql_servico_shopee('f')}) AND (NOT {_sql_servico_mercado('f')}))::int AS sum_avulso
      FROM filtradas f
    ),
    page AS (
      SELECT f.*
      FROM filtradas f
      ORDER BY COALESCE(f.ult_ts, f.operacional_ts, f.timestamp) DESC, f.id_saida DESC
      {limit_sql}
      {offset_sql}
    )
    SELECT
      t.total,
      t.sum_shopee,
      t.sum_mercado,
      t.sum_avulso,
      p.id_saida,
      p.timestamp,
      p.data,
      p.sub_base,
      p.username,
      p.entregador,
      p.entregador_id,
      p.motoboy_id,
      p.repasse_base_id,
      p.codigo,
      p.servico,
      p.status,
      p.base,
      p.is_grande,
      p.categoria_g_id,
      p.operacional_ts,
      p.ult_evento,
      p.ult_ts,
      p.ult_user_id,
      p.atr_ts,
      p.atr_evento,
      p.atr_user_id
    FROM totals t
    LEFT JOIN page p ON TRUE
    ORDER BY COALESCE(p.ult_ts, p.operacional_ts, p.timestamp) DESC NULLS LAST, p.id_saida DESC NULLS LAST
    """

    bind_args = [
        bindparam("eventos_atr", expanding=True),
        bindparam("eventos_inv", expanding=True),
        bindparam("eventos_filtro", expanding=True),
    ]
    if (not usa_entrada) and (not usa_leitura) and (de is not None or ate is not None):
        bind_args.append(bindparam("eventos_ui", expanding=True))
    else:
        params.pop("eventos_ui", None)
    stmt = text(sql).bindparams(*bind_args)
    if acao_eventos:
        stmt = stmt.bindparams(bindparam("acao_eventos", expanding=True))

    if limit is None:
        params.pop("limit", None)

    def _run():
        return db.execute(stmt, params).mappings().all()

    def _maybe_cache_set(payload: Dict[str, Any]) -> None:
        if use_cache:
            _listar_cache_set(cache_key, {k: v for k, v in payload.items() if k != "_cache"})

    rows = run_db_query_with_retry(db, _run)
    if not rows:
        empty = {
            "total": 0,
            "sumShopee": 0,
            "sumMercado": 0,
            "sumAvulso": 0,
            "items": [],
            "_cache": "MISS",
        }
        _maybe_cache_set(empty)
        return empty

    totals = {
        "total": int(rows[0]["total"] or 0),
        "sumShopee": int(rows[0]["sum_shopee"] or 0),
        "sumMercado": int(rows[0]["sum_mercado"] or 0),
        "sumAvulso": int(rows[0]["sum_avulso"] or 0),
    }

    page_rows_raw = [r for r in rows if r.get("id_saida") is not None]
    if not page_rows_raw:
        result = {
            "total": totals["total"],
            "sumShopee": totals["sumShopee"],
            "sumMercado": totals["sumMercado"],
            "sumAvulso": totals["sumAvulso"],
            "items": [],
            "_cache": "MISS",
        }
        _maybe_cache_set(result)
        return result

    page_ids = [int(r["id_saida"]) for r in page_rows_raw]
    historicos = _load_historico_tuples(db, page_ids)
    user_ids = [
        int(getattr(h, "user_id"))
        for h in historicos
        if getattr(h, "user_id", None) is not None
    ]
    user_map = _load_user_map(db, user_ids)
    ctx_map = build_operacional_ctx_from_historico_rows(page_ids, historicos, user_map)

    page_motoboy_ids = [
        int(r["motoboy_id"]) for r in page_rows_raw if r.get("motoboy_id") is not None
    ]
    page_motoboy_map = _load_motoboy_nome_map(db, page_motoboy_ids)
    from base_parceira_service import nomes_base_por_ids

    page_repasse_ids = [
        int(r["repasse_base_id"])
        for r in page_rows_raw
        if r.get("repasse_base_id") is not None
    ]
    page_repasse_map = nomes_base_por_ids(db, page_repasse_ids)

    items = []
    for r in page_rows_raw:
        row = SaidaListRow(
            id_saida=int(r["id_saida"]),
            timestamp=r["timestamp"],
            sub_base=r["sub_base"],
            username=r["username"],
            entregador=r["entregador"],
            entregador_id=r["entregador_id"],
            motoboy_id=r["motoboy_id"],
            repasse_base_id=r.get("repasse_base_id"),
            codigo=r["codigo"],
            servico=r["servico"],
            status=r["status"],
            base=r["base"],
            is_grande=bool(r["is_grande"] or False),
            categoria_g_id=r.get("categoria_g_id"),
            data=r.get("data"),
        )
        ctx = ctx_map.get(row.id_saida)
        if row.motoboy_id is not None:
            nome_exec = page_motoboy_map.get(int(row.motoboy_id)) or row.entregador
        elif row.repasse_base_id is not None:
            nome_exec = page_repasse_map.get(int(row.repasse_base_id)) or row.entregador
        else:
            nome_exec = row.entregador
        from name_normalizer import normalize_display_name
        nome_exec = normalize_display_name(nome_exec) if nome_exec else nome_exec
        items.append(montar_item(row, ctx, nome_exec))

    result = {
        "total": totals["total"],
        "sumShopee": totals["sumShopee"],
        "sumMercado": totals["sumMercado"],
        "sumAvulso": totals["sumAvulso"],
        "items": items,
        "_cache": "MISS",
    }
    _maybe_cache_set(result)
    return result
