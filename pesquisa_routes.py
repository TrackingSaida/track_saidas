"""PRD-021 — Pesquisa de satisfação ROTEVO.

Rotas públicas para preenchimento e rotas root para leitura/exportação.
Sem vínculo com usuário, owner, motoboy ou pedido.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import threading
import time
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from auth import get_current_user
from db import get_db
from models import PesquisaBetaContato, PesquisaResposta, User
from pesquisa_catalogo import (
    CAMPANHA_CODIGO,
    ENVIOS_POR_HORA_POR_IP,
    PERFIS,
    QUESTIONARIO_VERSAO,
    calcular_nps,
    campanha_aberta,
    extrair_campos_resumo,
    payload_publico,
    validar_respostas,
)

logger = logging.getLogger("routes.pesquisa")

public_router = APIRouter(prefix="/public/pesquisa", tags=["Pesquisa Pública"])
admin_router = APIRouter(prefix="/pesquisa", tags=["Pesquisa Root"])


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _client_ip(request: Request) -> str:
    fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if fwd:
        return fwd
    client = getattr(request, "client", None)
    return getattr(client, "host", None) or "desconhecido"


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class _JanelaLimiter:
    def __init__(self, limite: int, janela_s: float):
        self.limite = limite
        self.janela_s = janela_s
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def permitir(self, chave: str) -> bool:
        agora = time.monotonic()
        with self._lock:
            q = self._hits[chave]
            while q and agora - q[0] > self.janela_s:
                q.popleft()
            if len(q) >= self.limite:
                return False
            q.append(agora)
            return True


_ip_limiter = _JanelaLimiter(ENVIOS_POR_HORA_POR_IP, 3600.0)


def _require_root(user: User) -> None:
    role = getattr(user, "role", None)
    try:
        role_n = int(role) if role is not None else -1
    except (TypeError, ValueError):
        role_n = -1
    if role_n != 0:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Acesso restrito ao time ROTEVO.")


def _perfil_or_404(perfil: str) -> str:
    p = (perfil or "").strip().lower()
    if p not in PERFIS:
        raise HTTPException(status_code=404, detail="Perfil não encontrado.")
    return p


class EnvioPesquisaBody(BaseModel):
    aceite_privacidade: bool = False
    respostas: dict[str, Any] = Field(default_factory=dict)
    browser_token: Optional[str] = Field(default=None, max_length=80)
    website: Optional[str] = Field(default=None, max_length=200)  # honeypot


# ─── Públicas ───────────────────────────────────────────────────────────────


@public_router.get("/{perfil}")
def get_pesquisa_publica(perfil: str):
    p = _perfil_or_404(perfil)
    return payload_publico(p)


@public_router.post("/{perfil}/respostas", status_code=201)
def post_pesquisa_resposta(
    perfil: str,
    body: EnvioPesquisaBody,
    request: Request,
    db: Session = Depends(get_db),
):
    p = _perfil_or_404(perfil)

    # Honeypot: aceita sem gravar (não revela o filtro a bots).
    if (body.website or "").strip():
        logger.info("pesquisa_honeypot perfil=%s", p)
        return {"ok": True, "reenvio": False}

    if not campanha_aberta():
        raise HTTPException(status_code=410, detail="Esta pesquisa encerrou.")

    if not body.aceite_privacidade:
        raise HTTPException(
            status_code=422,
            detail={"field": "aceite_privacidade", "message": "É preciso confirmar o aceite."},
        )

    ip = _client_ip(request)
    if not _ip_limiter.permitir(f"{p}:{ip}"):
        raise HTTPException(status_code=429, detail="Muitas tentativas. Tente mais tarde.")

    limpo, erro = validar_respostas(p, body.respostas or {})
    if erro:
        raise HTTPException(status_code=422, detail={"field": "respostas", "message": erro})

    token = (body.browser_token or "").strip()
    token_hash = _hash_token(token) if token else None
    reenvio = False
    if token_hash:
        existe = db.scalar(
            select(PesquisaResposta.id).where(
                PesquisaResposta.campanha_codigo == CAMPANHA_CODIGO,
                PesquisaResposta.perfil == p,
                PesquisaResposta.browser_token_hash == token_hash,
            ).limit(1)
        )
        reenvio = existe is not None

    campos = extrair_campos_resumo(p, limpo)
    agora = _now()
    row = PesquisaResposta(
        campanha_codigo=CAMPANHA_CODIGO,
        questionario_versao=QUESTIONARIO_VERSAO,
        perfil=p,
        respostas=limpo,
        nps=campos["nps"],
        nps_faixa=campos["nps_faixa"],
        csat=campos["csat"],
        sistema_operacional=campos["sistema_operacional"],
        reenvio=reenvio,
        browser_token_hash=token_hash,
        ip_origem=ip,
        aceite_privacidade_em=agora,
    )
    db.add(row)
    db.flush()

    wa = campos.get("whatsapp_beta")
    if wa:
        db.add(
            PesquisaBetaContato(
                resposta_id=row.id,
                campanha_codigo=CAMPANHA_CODIGO,
                perfil=p,
                whatsapp=str(wa),
            )
        )

    db.commit()
    return {"ok": True, "reenvio": reenvio, "id": row.id}


# ─── Root ───────────────────────────────────────────────────────────────────


def _base_query(
    db: Session,
    *,
    perfil: Optional[str] = None,
    sistema_operacional: Optional[str] = None,
    incluir_reenvios: bool = False,
):
    q = select(PesquisaResposta).where(PesquisaResposta.campanha_codigo == CAMPANHA_CODIGO)
    if not incluir_reenvios:
        q = q.where(PesquisaResposta.reenvio.is_(False))
    if perfil:
        q = q.where(PesquisaResposta.perfil == perfil)
    if sistema_operacional:
        q = q.where(PesquisaResposta.sistema_operacional == sistema_operacional)
    return q


def _ranking_ids(rows: list[PesquisaResposta], chave: str, limite: int = 20) -> list[dict[str, Any]]:
    counter: Counter[str] = Counter()
    labels: dict[str, str] = {}
    for row in rows:
        valor = (row.respostas or {}).get(chave)
        if isinstance(valor, list):
            for item in valor:
                if isinstance(item, dict) and item.get("id"):
                    oid = str(item["id"])
                    counter[oid] += 1
                    labels[oid] = oid
        elif isinstance(valor, dict) and valor.get("id"):
            oid = str(valor["id"])
            counter[oid] += 1
            labels[oid] = oid
    return [
        {"id": oid, "total": total}
        for oid, total in counter.most_common(limite)
    ]


def _contagem_unica(rows: list[PesquisaResposta], chave: str) -> list[dict[str, Any]]:
    counter: Counter[str] = Counter()
    for row in rows:
        valor = (row.respostas or {}).get(chave)
        if isinstance(valor, dict) and valor.get("id"):
            counter[str(valor["id"])] += 1
        elif isinstance(valor, str):
            counter[valor] += 1
    return [{"id": k, "total": v} for k, v in counter.most_common()]


@admin_router.get("/resumo")
def get_pesquisa_resumo(
    perfil: Optional[str] = None,
    sistema_operacional: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_root(current_user)
    if perfil:
        perfil = _perfil_or_404(perfil)

    rows = list(db.scalars(_base_query(db, perfil=perfil, sistema_operacional=sistema_operacional)))
    reenvios_q = (
        select(func.count())
        .select_from(PesquisaResposta)
        .where(
            PesquisaResposta.campanha_codigo == CAMPANHA_CODIGO,
            PesquisaResposta.reenvio.is_(True),
        )
    )
    if perfil:
        reenvios_q = reenvios_q.where(PesquisaResposta.perfil == perfil)
    reenvios = db.scalar(reenvios_q) or 0

    por_perfil: dict[str, list[PesquisaResposta]] = {"admin": [], "motoboy": []}
    for r in rows:
        por_perfil.setdefault(r.perfil, []).append(r)

    def bloco(lista: list[PesquisaResposta]) -> dict[str, Any]:
        notas = [int(r.nps) for r in lista if r.nps is not None]
        return {
            "total": len(lista),
            "nps": calcular_nps(notas),
            "csat": _contagem_unica(lista, "A4") if lista and lista[0].perfil == "admin" else [],
            "facilidade_admin": _contagem_unica(lista, "A5") if lista and lista[0].perfil == "admin" else [],
            "facilidade_motoboy": _contagem_unica(lista, "M7") if lista and lista[0].perfil == "motoboy" else [],
            "ajuda_entrega": _contagem_unica(lista, "M8") if lista and lista[0].perfil == "motoboy" else [],
            "a6_por_faixa": _a6_por_faixa(lista) if lista and lista[0].perfil == "admin" else {},
            "rankings": {
                "A7": _ranking_ids(lista, "A7"),
                "A9": _ranking_ids(lista, "A9"),
                "A10": _ranking_ids(lista, "A10"),
                "A19": _ranking_ids(lista, "A19"),
                "A20": _ranking_ids(lista, "A20"),
                "M6": _ranking_ids(lista, "M6"),
                "M9": _ranking_ids(lista, "M9"),
                "M10": _ranking_ids(lista, "M10"),
                "M11": _ranking_ids(lista, "M11"),
            },
            "outros_sistemas": {
                "A18": _contagem_unica(lista, "A18"),
                "A21": _contagem_unica(lista, "A21"),
            },
            "whatsapp": {
                "A11": _contagem_unica(lista, "A11"),
                "A12": _contagem_unica(lista, "A12"),
                "A13": _ranking_ids(lista, "A13"),
                "A14": _ranking_ids(lista, "A14"),
            },
        }

    admin_rows = por_perfil.get("admin") or []
    moto_rows = por_perfil.get("motoboy") or []
    todas_notas = [int(r.nps) for r in rows if r.nps is not None]

    beta_q = select(func.count()).select_from(PesquisaBetaContato).where(
        PesquisaBetaContato.campanha_codigo == CAMPANHA_CODIGO
    )
    if perfil:
        beta_q = beta_q.where(PesquisaBetaContato.perfil == perfil)
    beta_total = db.scalar(beta_q) or 0

    return {
        "campanha": {
            "codigo": CAMPANHA_CODIGO,
            "versao": QUESTIONARIO_VERSAO,
            "aberta": campanha_aberta(),
        },
        "filtros": {
            "perfil": perfil,
            "sistema_operacional": sistema_operacional,
        },
        "reenvios": int(reenvios),
        "beta_interessados": int(beta_total),
        "consolidado": {
            "total": len(rows),
            "nps": calcular_nps(todas_notas),
        },
        "admin": bloco(admin_rows) if (not perfil or perfil == "admin") else None,
        "motoboy": bloco(moto_rows) if (not perfil or perfil == "motoboy") else None,
    }


def _a6_por_faixa(rows: list[PesquisaResposta]) -> dict[str, Any]:
    faixas = {"promotor": [], "neutro": [], "detrator": []}
    for r in rows:
        faixa = (r.respostas or {}).get("A6_faixa") or r.nps_faixa
        if faixa in faixas:
            faixas[faixa].append(r)
    out = {}
    for faixa, lista in faixas.items():
        out[faixa] = {
            "total": len(lista),
            "itens": _ranking_ids(lista, "A6"),
        }
    return out


@admin_router.get("/textos")
def get_pesquisa_textos(
    perfil: Optional[str] = None,
    campo: Optional[str] = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_root(current_user)
    if perfil:
        perfil = _perfil_or_404(perfil)
    limit = max(1, min(limit, 500))
    campos = {
        "A3", "A15", "M5", "M12",
        "A7_outra", "A9_outra", "A19_outra", "A20_outra", "M9_outra", "M10_outro",
    }
    if campo and campo not in campos and not campo.endswith("_outra") and not campo.endswith("_outro"):
        # permite campos conhecidos + textos de "outra"
        pass

    rows = list(
        db.scalars(
            _base_query(db, perfil=perfil).order_by(PesquisaResposta.created_at.desc()).limit(500)
        )
    )
    out = []
    for r in rows:
        resp = r.respostas or {}
        candidatos = []
        for key in ("A3", "A15", "M5", "M12"):
            if key in resp and isinstance(resp[key], str) and resp[key].strip():
                candidatos.append({"campo": key, "texto": resp[key]})
        for key in ("A7", "A9", "A13", "A14", "A19", "A20", "M3", "M9", "M10"):
            valor = resp.get(key)
            if isinstance(valor, list):
                for item in valor:
                    if isinstance(item, dict) and item.get("texto"):
                        candidatos.append({"campo": f"{key}_outra", "texto": item["texto"]})
            elif isinstance(valor, dict) and valor.get("texto"):
                candidatos.append({"campo": f"{key}_outra", "texto": valor["texto"]})
        for c in candidatos:
            if campo and c["campo"] != campo:
                continue
            out.append(
                {
                    "id": r.id,
                    "perfil": r.perfil,
                    "created_at": f"{r.created_at.isoformat()}Z" if r.created_at else None,
                    "campo": c["campo"],
                    "texto": c["texto"],
                    "nps": r.nps,
                }
            )
            if len(out) >= limit:
                return {"items": out}
    return {"items": out}


@admin_router.get("/beta")
def get_pesquisa_beta(
    perfil: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_root(current_user)
    if perfil:
        perfil = _perfil_or_404(perfil)
    q = select(PesquisaBetaContato).where(PesquisaBetaContato.campanha_codigo == CAMPANHA_CODIGO)
    if perfil:
        q = q.where(PesquisaBetaContato.perfil == perfil)
    q = q.order_by(PesquisaBetaContato.created_at.desc())
    rows = list(db.scalars(q))
    return {
        "total": len(rows),
        "items": [
            {
                "id": r.id,
                "perfil": r.perfil,
                "whatsapp": r.whatsapp,
                "resposta_id": r.resposta_id,
                "created_at": f"{r.created_at.isoformat()}Z" if r.created_at else None,
            }
            for r in rows
        ],
    }


def _csv_response(filename: str, rows: list[list[Any]], header: list[str]) -> Response:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(header)
    writer.writerows(rows)
    content = buf.getvalue()
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@admin_router.get("/export/respostas.csv")
def export_respostas_csv(
    perfil: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_root(current_user)
    if perfil:
        perfil = _perfil_or_404(perfil)
    rows = list(
        db.scalars(_base_query(db, perfil=perfil, incluir_reenvios=True).order_by(PesquisaResposta.id))
    )
    data = []
    for r in rows:
        # Remove WhatsApp de teste do JSON exportado
        resp = dict(r.respostas or {})
        resp.pop("A17", None)
        resp.pop("M14", None)
        data.append(
            [
                r.id,
                r.campanha_codigo,
                r.questionario_versao,
                r.perfil,
                r.nps,
                r.nps_faixa,
                r.csat or "",
                r.sistema_operacional or "",
                "1" if r.reenvio else "0",
                r.created_at.isoformat() if r.created_at else "",
                json.dumps(resp, ensure_ascii=False),
            ]
        )
    return _csv_response(
        "pesquisa-respostas.csv",
        data,
        [
            "id",
            "campanha",
            "versao",
            "perfil",
            "nps",
            "nps_faixa",
            "csat",
            "sistema_operacional",
            "reenvio",
            "created_at",
            "respostas_json",
        ],
    )


@admin_router.get("/export/beta.csv")
def export_beta_csv(
    perfil: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_root(current_user)
    if perfil:
        perfil = _perfil_or_404(perfil)
    q = select(PesquisaBetaContato).where(PesquisaBetaContato.campanha_codigo == CAMPANHA_CODIGO)
    if perfil:
        q = q.where(PesquisaBetaContato.perfil == perfil)
    q = q.order_by(PesquisaBetaContato.id)
    rows = list(db.scalars(q))
    data = [
        [
            r.id,
            r.perfil,
            r.whatsapp,
            r.resposta_id or "",
            r.created_at.isoformat() if r.created_at else "",
        ]
        for r in rows
    ]
    return _csv_response(
        "pesquisa-beta.csv",
        data,
        ["id", "perfil", "whatsapp", "resposta_id", "created_at"],
    )
