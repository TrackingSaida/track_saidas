"""Onboarding do seller: links de convite, cadastro público, OAuth e senha do portal."""
from __future__ import annotations

import logging
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from auth import _coerce_role_int, get_current_user, get_password_hash
from db import get_db
from models import (
    BasePreco,
    BaseSellerDados,
    Owner,
    SellerConvite,
    SellerConviteUso,
    SellerPortalAccess,
    User,
)
from seller_onboarding_oauth import novo_oauth_state
from seller_portal_auth import issue_seller_token
from validators_br import is_cep_valido, is_cnpj_valido, is_uf_valida, only_digits

logger = logging.getLogger("routes.seller_convite")

public_router = APIRouter(prefix="/public", tags=["Convite Seller"])
admin_router = APIRouter(prefix="/convite-seller", tags=["Convite Seller"])

VALIDADE_PADRAO_DIAS = 7
LIMITE_USOS_PADRAO = 20
CADASTROS_POR_HORA_POR_IP = 8
SENHAS_TRIVIAIS = frozenset(
    {
        "12345678",
        "123456789",
        "password",
        "senha123",
        "qwerty12",
        "abc12345",
    }
)

MENSAGEM_CONVITE_INVALIDO = {
    "invalido": "Este link não está mais ativo.",
    "expirado": "Este link expirou.",
    "esgotado": "Este link já atingiu o limite de cadastros.",
    "owner_inativo": "Este link não está mais ativo.",
}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return f"{dt.isoformat()}Z" if dt else None


def _client_ip(request: Request) -> str:
    fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if fwd:
        return fwd
    client = getattr(request, "client", None)
    return getattr(client, "host", None) or "desconhecido"


def field_error(status_code: int, field: Optional[str], message: str, **extra: Any) -> HTTPException:
    detail: dict[str, Any] = {"field": field, "message": message}
    detail.update(extra)
    return HTTPException(status_code=status_code, detail=detail)


class _JanelaLimiter:
    def __init__(self, limite: int, janela_s: float):
        self.limite = limite
        self.janela_s = janela_s
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def permitir(self, chave: str, agora: Optional[float] = None) -> bool:
        agora = time.monotonic() if agora is None else agora
        with self._lock:
            q = self._hits[chave]
            while q and agora - q[0] > self.janela_s:
                q.popleft()
            if len(q) >= self.limite:
                return False
            q.append(agora)
            return True


_consulta_limiter = _JanelaLimiter(40, 60.0)


def _texto(value: Optional[str]) -> str:
    return " ".join((value or "").split())


def _owner_da_sub_base(db: Session, sub_base: str) -> Optional[Owner]:
    return db.scalar(select(Owner).where(Owner.sub_base == sub_base).limit(1))


def nome_exibicao_owner(owner: Optional[Owner]) -> str:
    if not owner:
        return ""
    return (getattr(owner, "nome_fantasia", None) or "").strip() or (owner.username or "").strip()


def senha_trivial(senha: str) -> bool:
    s = (senha or "").lower()
    return s in SENHAS_TRIVIAIS or len(set(s)) == 1


def _usos(db: Session, convite_id: int) -> int:
    return int(
        db.scalar(
            select(func.count()).select_from(SellerConviteUso).where(SellerConviteUso.convite_id == convite_id)
        )
        or 0
    )


def status_convite(
    convite: Optional[SellerConvite],
    owner: Optional[Owner],
    usos: int,
    agora: Optional[datetime] = None,
) -> Optional[str]:
    agora = agora or _now()
    if convite is None or not convite.ativo:
        return "invalido"
    if convite.expira_em is None or convite.expira_em <= agora:
        return "expirado"
    if convite.limite_usos is not None and usos >= int(convite.limite_usos):
        return "esgotado"
    if owner is None or not owner.ativo:
        return "owner_inativo"
    from clientes_modo import owner_trabalha_com_sellers

    if not owner_trabalha_com_sellers(owner):
        return "invalido"
    return None


def _carregar_convite(db: Session, token: str, *, travar: bool = False) -> Optional[SellerConvite]:
    tk = (token or "").strip()
    if not tk or len(tk) > 128:
        return None
    stmt = select(SellerConvite).where(SellerConvite.token == tk)
    if travar:
        stmt = stmt.with_for_update()
    return db.scalar(stmt)


def _convite_out(convite: Optional[SellerConvite], usos: int) -> Optional[dict]:
    if convite is None:
        return None
    agora = _now()
    return {
        "id": convite.id,
        "token": convite.token,
        "tipo": convite.tipo,
        "id_base": convite.id_base,
        "expira_em": _iso(convite.expira_em),
        "limite_usos": convite.limite_usos,
        "usos": usos,
        "ativo": bool(convite.ativo),
        "expirado": bool(convite.expira_em and convite.expira_em <= agora),
        "esgotado": bool(convite.limite_usos is not None and usos >= int(convite.limite_usos)),
        "created_at": _iso(convite.created_at),
    }


def _admin_transportadora(db: Session, current_user: User) -> Owner:
    if _coerce_role_int(getattr(current_user, "role", None)) not in (0, 1):
        raise HTTPException(403, "Acesso restrito a administradores.")
    from clientes_modo import exigir_staff_trabalha_sellers

    exigir_staff_trabalha_sellers(db, current_user)
    sub_base = (getattr(current_user, "sub_base", None) or "").strip()
    if not sub_base:
        raise HTTPException(403, "Usuário sem sub_base definida.")
    owner = db.scalar(select(Owner).where(Owner.sub_base == sub_base))
    if not owner:
        raise HTTPException(404, "Owner não encontrado para esta sub_base.")
    return owner


def _uso_atual(db: Session, convite: SellerConvite) -> Optional[SellerConviteUso]:
    return db.scalar(
        select(SellerConviteUso)
        .where(
            SellerConviteUso.convite_id == convite.id,
            SellerConviteUso.sub_base == convite.sub_base,
        )
        .order_by(SellerConviteUso.id.desc())
        .limit(1)
    )


def _uso_por_token(db: Session, convite: SellerConvite, uso_token: Optional[str]) -> Optional[SellerConviteUso]:
    tk = (uso_token or "").strip()
    if not tk or len(tk) > 128:
        return None
    return db.scalar(
        select(SellerConviteUso).where(
            SellerConviteUso.convite_id == convite.id,
            SellerConviteUso.sub_base == convite.sub_base,
            SellerConviteUso.uso_token == tk,
        )
    )


def _uso_do_fluxo(db: Session, convite: SellerConvite, uso_token: Optional[str]) -> Optional[SellerConviteUso]:
    """Só o uso_token desta sessão retoma o onboarding. O link sozinho não devolve progresso."""
    return _uso_por_token(db, convite, uso_token)


def _garantir_uso_token(uso: SellerConviteUso) -> str:
    if not (uso.uso_token or "").strip():
        uso.uso_token = secrets.token_urlsafe(24)
    return uso.uso_token


def _progresso(
    db: Session,
    convite: SellerConvite,
    uso: Optional[SellerConviteUso],
    *,
    base: Optional[BasePreco] = None,
    dados: Optional[BaseSellerDados] = None,
) -> dict[str, Any]:
    id_base = None
    if uso is not None:
        if convite.tipo == "seller" and convite.id_base:
            id_base = convite.id_base
        else:
            id_base = uso.id_base
    if base is None and id_base:
        base = _seller_da_sub(db, convite.sub_base, int(id_base))
    if dados is None and id_base:
        dados = db.scalar(select(BaseSellerDados).where(BaseSellerDados.base_id == int(id_base)).limit(1))
    portal = False
    if id_base:
        access = db.scalar(
            select(SellerPortalAccess).where(
                SellerPortalAccess.sub_base == convite.sub_base,
                SellerPortalAccess.id_base == int(id_base),
                SellerPortalAccess.ativo.is_(True),
            )
        )
        portal = bool(access) and not bool(getattr(access, "must_change_password", True))
    locais = _lojas_locais(db, convite.sub_base, id_base) if uso is not None else {"ml": False, "shopee": False}
    return {
        "aceite": bool(uso and uso.aceite_privacidade_em),
        "cobertura": bool(uso and getattr(uso, "cobertura_confirmada_em", None)),
        "cadastro": cadastro_progresso(uso, dados),
        "ml": bool(locais["ml"]),
        "shopee": bool(locais["shopee"]),
        "portal": bool((uso and (uso.portal_criado or getattr(uso, "portal_pulado", False))) or portal),
    }


def cadastro_progresso(uso: Optional[SellerConviteUso], dados: Optional[BaseSellerDados]) -> bool:
    """CEP sozinho, gravado na cobertura, não conclui a etapa Dados."""
    if uso is not None and (getattr(uso, "cadastro_em", None) or getattr(uso, "dados_pulado", False)):
        return True
    if dados is None:
        return False
    return any(
        (getattr(dados, campo, None) or "").strip()
        for campo in ("cnpj", "rua", "numero", "complemento", "bairro", "cidade", "estado")
    )


def _dados_out(dados: Optional[BaseSellerDados], base: Optional[BasePreco]) -> Optional[dict]:
    if dados is None and base is None:
        return None
    return {
        "nome": (base.base if base else "") or "",
        "cnpj": getattr(dados, "cnpj", None) or "",
        "cep": getattr(dados, "cep", None) or "",
        "rua": getattr(dados, "rua", None) or "",
        "numero": getattr(dados, "numero", None) or "",
        "complemento": getattr(dados, "complemento", None) or "",
        "bairro": getattr(dados, "bairro", None) or "",
        "cidade": getattr(dados, "cidade", None) or "",
        "estado": getattr(dados, "estado", None) or "",
    }


class ConviteGerarIn(BaseModel):
    validade_dias: int = Field(default=VALIDADE_PADRAO_DIAS, ge=1, le=30)
    limite_usos: Optional[int] = Field(default=LIMITE_USOS_PADRAO, ge=1, le=100)


class CadastroSellerIn(BaseModel):
    nome: Optional[str] = None
    cnpj: Optional[str] = None
    cep: Optional[str] = None
    rua: Optional[str] = None
    numero: Optional[str] = None
    complemento: Optional[str] = None
    bairro: Optional[str] = None
    cidade: Optional[str] = None
    estado: Optional[str] = None
    aceite_privacidade: Optional[bool] = None
    website: Optional[str] = None
    uso_token: Optional[str] = None
    pular: Optional[bool] = None


class AceiteIn(BaseModel):
    aceite_privacidade: Optional[bool] = None
    website: Optional[str] = None
    uso_token: Optional[str] = None


class CoberturaConfirmIn(BaseModel):
    uso_token: Optional[str] = None
    pular: Optional[bool] = None
    cep: Optional[str] = None
    regioes: Optional[list[str]] = None


class OauthIn(BaseModel):
    canal: str
    uso_token: Optional[str] = None


class PortalSenhaIn(BaseModel):
    senha: Optional[str] = None
    confirmar_senha: Optional[str] = None
    uso_token: Optional[str] = None
    pular: Optional[bool] = None


def validar_cadastro(body: CadastroSellerIn) -> dict[str, str]:
    def erro(field: str, message: str) -> HTTPException:
        return field_error(status.HTTP_422_UNPROCESSABLE_ENTITY, field, message)

    nome = _texto(body.nome)
    if nome and not 2 <= len(nome) <= 80:
        raise erro("nome", "Informe o nome do seller.")
    cnpj = only_digits(body.cnpj)
    if cnpj and not is_cnpj_valido(cnpj):
        raise erro("cnpj", "CNPJ inválido. Confira os números.")
    cep = only_digits(body.cep)
    if cep and not is_cep_valido(cep):
        raise erro("cep", "Informe um CEP com 8 números.")
    endereco = {}
    for campo in ("rua", "numero", "bairro", "cidade"):
        valor = _texto(getattr(body, campo))
        if valor and len(valor) > 120:
            raise erro(campo, "Campo muito longo.")
        endereco[campo] = valor
    estado = (body.estado or "").strip().upper()
    if estado and not is_uf_valida(estado):
        raise erro("estado", "Informe a UF (ex.: SP).")
    return {
        "nome": nome,
        "cnpj": cnpj,
        "cep": cep,
        "complemento": _texto(body.complemento)[:120],
        "estado": estado,
        **endereco,
    }


def _tem_complementar(dados: dict[str, str]) -> bool:
    return any((dados.get(k) or "").strip() for k in ("cnpj", "cep", "rua", "numero", "complemento", "bairro", "cidade", "estado"))


def _upsert_dados(db: Session, owner: Owner, id_base: int, dados: dict[str, str]) -> Optional[BaseSellerDados]:
    if not _tem_complementar(dados):
        return db.scalar(select(BaseSellerDados).where(BaseSellerDados.base_id == int(id_base)).limit(1))
    row = db.scalar(select(BaseSellerDados).where(BaseSellerDados.base_id == int(id_base)).limit(1))
    if row is None:
        row = BaseSellerDados(
            owner_id=int(owner.id_owner),
            base_id=int(id_base),
            cnpj=dados["cnpj"] or None,
            rua=dados["rua"] or None,
            numero=dados["numero"] or None,
            complemento=dados["complemento"] or None,
            bairro=dados["bairro"] or None,
            cidade=dados["cidade"] or None,
            estado=dados["estado"] or None,
            cep=dados["cep"] or None,
        )
        db.add(row)
    else:
        if dados["cnpj"]:
            row.cnpj = dados["cnpj"]
        if dados["rua"]:
            row.rua = dados["rua"]
        if dados["numero"]:
            row.numero = dados["numero"]
        if dados["complemento"]:
            row.complemento = dados["complemento"]
        if dados["bairro"]:
            row.bairro = dados["bairro"]
        if dados["cidade"]:
            row.cidade = dados["cidade"]
        if dados["estado"]:
            row.estado = dados["estado"]
        if dados["cep"]:
            row.cep = dados["cep"]
    db.flush()
    return row


def _seller_da_sub(db: Session, sub_base: str, id_base: int) -> Optional[BasePreco]:
    return db.scalar(select(BasePreco).where(BasePreco.id_base == int(id_base), BasePreco.sub_base == sub_base))


def _id_base_fluxo(convite: SellerConvite, uso: Optional[SellerConviteUso]) -> Optional[int]:
    if convite.tipo == "seller" and convite.id_base:
        return int(convite.id_base)
    if uso is not None and uso.id_base:
        return int(uso.id_base)
    return None


def _cobertura_publica(db: Session, sub_base: str) -> dict[str, Any]:
    from cobertura_cep_service import list_prefixos_ativos, listar_cobertura_estruturada

    estrutura = listar_cobertura_estruturada(db, sub_base)
    prefixos = list_prefixos_ativos(db, sub_base)
    ilimitada = not bool(prefixos)
    out: dict[str, Any] = {
        "modo": estrutura.get("modo") or ("ilimitado" if ilimitada else "prefixos"),
        "prefixos": prefixos,
        "ilimitada": ilimitada,
    }
    if not ilimitada:
        from cobertura_mapa_catalogo import catalogo_por_nome, catalogo_regioes

        ordem_catalogo = {item["nome"]: idx for idx, item in enumerate(catalogo_regioes())}
        regioes_pub = []
        for idx, reg in enumerate(estrutura.get("regioes") or []):
            nome = (reg.get("nome") or "").strip()
            if not nome:
                continue
            item = {"nome": nome, "bairros": [], "grupo": ""}
            cat = catalogo_por_nome(nome)
            if cat is not None:
                item["grupo"] = cat.get("grupo") or ""
                item["bairros"] = list(cat.get("bairros") or [])
            pos = ordem_catalogo.get(nome)
            regioes_pub.append((0 if pos is not None else 1, pos if pos is not None else idx, item))
        regioes_pub.sort(key=lambda row: (row[0], row[1]))
        out["regioes"] = [row[2] for row in regioes_pub]
        out["prefixos_sem_regiao"] = list(estrutura.get("prefixos_sem_regiao") or [])
    if ilimitada:
        from cobertura_mapa_service import listar_mapa

        mapa = listar_mapa(db, sub_base)
        out["mapa"] = {
            "regioes": [
                {
                    "codigo": item.get("codigo"),
                    "nome": item.get("nome"),
                    "municipio": item.get("municipio"),
                    "grupo": item.get("grupo"),
                    "prefixos": item.get("prefixos") or [],
                    "bairros": item.get("bairros") or [],
                    "svg_x": item.get("svg_x"),
                    "svg_y": item.get("svg_y"),
                    "svg_w": item.get("svg_w"),
                    "svg_h": item.get("svg_h"),
                    "salvavel": bool(item.get("salvavel")),
                    "marcado": bool(item.get("marcado")),
                }
                for item in mapa.get("regioes") or []
            ]
        }
    return out


def _codigos_regioes(valores: Optional[list[str]]) -> list[str]:
    out: list[str] = []
    for bruto in valores or []:
        codigo = str(bruto or "").strip()
        if codigo and codigo not in out:
            out.append(codigo)
    return out


def _gravar_regioes_cobertura(db: Session, sub_base: str, regioes: list[str]) -> None:
    from cobertura_mapa_catalogo import catalogo_por_codigo
    from cobertura_mapa_service import marcar_regiao
    from seller_minimo_service import cobertura_atual_conflita_com_outras, mensagem_conflito_cobertura_operacao

    if not regioes:
        raise HTTPException(422, "Marque as áreas que a loja atende, ou pule esta etapa.")
    for codigo in regioes:
        item = catalogo_por_codigo(codigo)
        if item is None:
            raise HTTPException(422, "Região do mapa não encontrada.")
        if not item.get("salvavel"):
            raise HTTPException(422, "Esta área ainda não tem prefixo de CEP no ROTEVO.")
    for codigo in regioes:
        marcar_regiao(db, sub_base, codigo)
    if cobertura_atual_conflita_com_outras(db, sub_base):
        raise HTTPException(409, mensagem_conflito_cobertura_operacao(db, sub_base))


def _lojas_locais(db: Session, sub_base: str, id_base: Optional[int]) -> dict[str, Any]:
    from seller_minimo_service import conexao_ml_local, conexao_shopee_local

    ml = conexao_ml_local(db, sub_base, id_base)
    shopee = conexao_shopee_local(db, sub_base, id_base)
    return {
        "ml": bool(ml),
        "shopee": bool(shopee),
        "ml_id": int(ml.user_id_ml) if ml is not None else None,
        "shopee_id": int(shopee.shop_id) if shopee is not None else None,
    }


def _marcar_lojas_locais(db: Session, convite: SellerConvite, uso: SellerConviteUso) -> None:
    from seller_minimo_service import (
        cobertura_conflita_ml,
        cobertura_conflita_shopee,
        mensagem_conflito_loja,
    )

    id_base = _id_base_fluxo(convite, uso)
    locais = _lojas_locais(db, convite.sub_base, id_base)
    if locais["ml_id"] and cobertura_conflita_ml(db, int(locais["ml_id"]), convite.sub_base):
        raise HTTPException(
            409,
            mensagem_conflito_loja(db, convite.sub_base, canal="ml", canal_id=int(locais["ml_id"])),
        )
    if locais["shopee_id"] and cobertura_conflita_shopee(db, int(locais["shopee_id"]), convite.sub_base):
        raise HTTPException(
            409,
            mensagem_conflito_loja(db, convite.sub_base, canal="shopee", canal_id=int(locais["shopee_id"])),
        )
    if locais["ml"]:
        uso.ml_autorizado = True
    if locais["shopee"]:
        uso.shopee_autorizado = True
    cep = (getattr(uso, "cep_informado", None) or "").strip()
    if cep and id_base:
        owner = _owner_da_sub_base(db, convite.sub_base)
        if owner is not None:
            _upsert_dados(
                db,
                owner,
                int(id_base),
                {
                    "cnpj": "",
                    "cep": cep,
                    "rua": "",
                    "numero": "",
                    "complemento": "",
                    "bairro": "",
                    "cidade": "",
                    "estado": "",
                },
            )


def _criar_uso(
    db: Session,
    convite: SellerConvite,
    *,
    ip: str,
    uso: Optional[SellerConviteUso],
) -> SellerConviteUso:
    agora = _now()
    if uso is None:
        uso = SellerConviteUso(
            convite_id=convite.id,
            sub_base=convite.sub_base,
            id_base=int(convite.id_base) if convite.tipo == "seller" and convite.id_base else None,
            uso_token=secrets.token_urlsafe(24),
            ip_origem=ip,
            aceite_privacidade_em=agora,
            created_at=agora,
        )
        db.add(uso)
    else:
        if convite.tipo == "seller" and convite.id_base:
            uso.id_base = int(convite.id_base)
        uso.aceite_privacidade_em = uso.aceite_privacidade_em or agora
        _garantir_uso_token(uso)
    return uso


def _exigir_fluxo(
    db: Session,
    convite: Optional[SellerConvite],
    owner: Optional[Owner],
    uso: Optional[SellerConviteUso],
) -> None:
    motivo = status_convite(convite, owner, _usos(db, convite.id) if convite else 0)
    if motivo == "esgotado" and uso is not None:
        motivo = None
    if motivo:
        raise HTTPException(410, MENSAGEM_CONVITE_INVALIDO[motivo])


# ============================================================
# Público
# ============================================================


@public_router.get("/convite-seller/{token}")
def consultar_convite(
    token: str,
    request: Request,
    u: str = Query(""),
    db: Session = Depends(get_db),
):
    if not _consulta_limiter.permitir(_client_ip(request)):
        raise HTTPException(429, "Muitas consultas. Aguarde um instante.")
    convite = _carregar_convite(db, token)
    owner = _owner_da_sub_base(db, convite.sub_base) if convite else None
    usos = _usos(db, convite.id) if convite else 0
    uso = _uso_do_fluxo(db, convite, u) if convite else None
    motivo = status_convite(convite, owner, usos)
    if motivo == "esgotado" and uso is not None:
        motivo = None
    if motivo:
        return {"valido": False, "motivo": motivo, "mensagem": MENSAGEM_CONVITE_INVALIDO[motivo]}
    base = None
    dados = None
    if convite.tipo == "seller" and convite.id_base:
        base = _seller_da_sub(db, convite.sub_base, int(convite.id_base))
        if base is None:
            return {"valido": False, "motivo": "invalido", "mensagem": MENSAGEM_CONVITE_INVALIDO["invalido"]}
        if uso is not None:
            dados = db.scalar(select(BaseSellerDados).where(BaseSellerDados.base_id == int(base.id_base)).limit(1))
    elif uso and uso.id_base:
        base = _seller_da_sub(db, convite.sub_base, int(uso.id_base))
        if base:
            dados = db.scalar(select(BaseSellerDados).where(BaseSellerDados.base_id == int(base.id_base)).limit(1))
    uso_token = None
    cobertura = _cobertura_publica(db, convite.sub_base)
    if uso is not None:
        uso_token = _garantir_uso_token(uso)
        db.commit()
    elif cobertura.get("mapa"):
        db.commit()
    from clientes_modo import owner_trabalha_com_sellers

    sessao = uso is not None
    locais = {"ml": False, "shopee": False}
    if sessao:
        locais = _lojas_locais(db, convite.sub_base, _id_base_fluxo(convite, uso))
    progresso = _progresso(db, convite, uso, base=base if sessao or convite.tipo != "seller" else None, dados=dados)
    if sessao and locais["ml"]:
        progresso["ml"] = True
    if sessao and locais["shopee"]:
        progresso["shopee"] = True
    from seller_minimo_service import nome_placeholder_seller

    nome_seller = None
    if base and (sessao or convite.tipo != "seller") and not nome_placeholder_seller(base):
        nome_seller = (base.base or "").strip() or None
    dados_pub = None
    if sessao or convite.tipo != "seller":
        dados_pub = _dados_out(dados, base)
        cep_pendente = (getattr(uso, "cep_informado", None) or "").strip() if uso is not None else ""
        if cep_pendente:
            if dados_pub is None:
                dados_pub = _dados_out(None, base) or {
                    "nome": "",
                    "cnpj": "",
                    "cep": "",
                    "rua": "",
                    "numero": "",
                    "complemento": "",
                    "bairro": "",
                    "cidade": "",
                    "estado": "",
                }
            if not (dados_pub.get("cep") or "").strip():
                dados_pub["cep"] = cep_pendente
            if dados_pub.get("nome") and nome_placeholder_seller(base):
                dados_pub["nome"] = ""
    return {
        "valido": True,
        "tipo": convite.tipo,
        "nome_owner": nome_exibicao_owner(owner),
        "seller_nome": nome_seller,
        "dados": dados_pub,
        "progresso": progresso,
        "uso_token": uso_token,
        "cobertura": cobertura,
        "loja_ja_autenticada": bool(sessao and (locais["ml"] or locais["shopee"])),
        "canais_autenticados": {"ml": bool(sessao and locais["ml"]), "shopee": bool(sessao and locais["shopee"])},
        "portal_disponivel": owner_trabalha_com_sellers(owner),
    }


@public_router.post("/convite-seller/{token}/aceite")
def registrar_aceite(
    token: str,
    body: AceiteIn,
    request: Request,
    db: Session = Depends(get_db),
):
    if body.aceite_privacidade is not True:
        raise field_error(422, "aceite_privacidade", "Aceite a Política de Privacidade para continuar.")
    if (body.website or "").strip():
        logger.warning("Honeypot preenchido no convite de seller; aceite ignorado.")
        return {"ok": True}

    ip = _client_ip(request)
    try:
        convite = _carregar_convite(db, token, travar=True)
        owner = _owner_da_sub_base(db, convite.sub_base) if convite else None
        uso = _uso_do_fluxo(db, convite, body.uso_token) if convite else None
        _exigir_fluxo(db, convite, owner, uso)
        if convite.tipo == "seller":
            if not convite.id_base or _seller_da_sub(db, convite.sub_base, int(convite.id_base)) is None:
                raise field_error(status.HTTP_410_GONE, None, MENSAGEM_CONVITE_INVALIDO["invalido"])

        recentes = (
            db.scalar(
                select(func.count()).select_from(SellerConviteUso).where(
                    SellerConviteUso.ip_origem == ip,
                    SellerConviteUso.created_at >= _now() - timedelta(hours=1),
                )
            )
            or 0
        )
        if uso is None and int(recentes) >= CADASTROS_POR_HORA_POR_IP:
            raise field_error(
                status.HTTP_429_TOO_MANY_REQUESTS,
                None,
                "Muitos cadastros feitos desta rede. Tente mais tarde.",
            )

        uso = _criar_uso(db, convite, ip=ip, uso=uso)
        db.commit()
        db.refresh(uso)
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        logger.exception("Erro no aceite do convite de seller")
        raise field_error(status.HTTP_500_INTERNAL_SERVER_ERROR, None, "Erro ao salvar o aceite. Tente novamente.")

    return {"ok": True, "uso_token": uso.uso_token, "progresso": _progresso(db, convite, uso)}


def _salvar_cep_loja(db: Session, convite: SellerConvite, owner: Owner, uso: SellerConviteUso, cep: str) -> None:
    id_base = _id_base_fluxo(convite, uso)
    if id_base is None:
        uso.cep_informado = cep
        return
    base = _seller_da_sub(db, convite.sub_base, int(id_base))
    if base is None:
        raise HTTPException(410, MENSAGEM_CONVITE_INVALIDO["invalido"])
    _upsert_dados(
        db,
        owner,
        int(id_base),
        {
            "cnpj": "",
            "cep": cep,
            "rua": "",
            "numero": "",
            "complemento": "",
            "bairro": "",
            "cidade": "",
            "estado": "",
        },
    )
    uso.cep_informado = cep


@public_router.post("/convite-seller/{token}/cobertura")
def confirmar_cobertura(token: str, body: CoberturaConfirmIn, db: Session = Depends(get_db)):
    convite = _carregar_convite(db, token, travar=True)
    owner = _owner_da_sub_base(db, convite.sub_base) if convite else None
    if owner is not None:
        db.scalar(select(Owner).where(Owner.id_owner == owner.id_owner).with_for_update())
    uso = _uso_do_fluxo(db, convite, body.uso_token) if convite else None
    _exigir_fluxo(db, convite, owner, uso)
    if uso is None or not uso.aceite_privacidade_em:
        raise HTTPException(422, "Aceite a Política de Privacidade para continuar.")
    cobertura = _cobertura_publica(db, convite.sub_base)
    if body.pular and not cobertura.get("ilimitada"):
        raise HTTPException(422, "Confirme a área de cobertura desta operação para continuar.")
    cep = only_digits(body.cep)
    if cep:
        raise HTTPException(422, "Marque as áreas que a loja atende. O CEP não é pedido nesta etapa.")
    regioes = _codigos_regioes(body.regioes)
    if regioes and not cobertura.get("ilimitada"):
        regioes = []
    uso.cobertura_confirmada_em = _now()
    try:
        if not body.pular and cobertura.get("ilimitada"):
            _gravar_regioes_cobertura(db, convite.sub_base, regioes)
        _marcar_lojas_locais(db, convite, uso)
    except HTTPException:
        db.rollback()
        raise
    token_uso = _garantir_uso_token(uso)
    db.commit()
    db.refresh(uso)
    locais = _lojas_locais(db, convite.sub_base, _id_base_fluxo(convite, uso))
    return {
        "ok": True,
        "uso_token": token_uso,
        "progresso": _progresso(db, convite, uso),
        "cobertura": _cobertura_publica(db, convite.sub_base),
        "loja_ja_autenticada": bool(locais["ml"] or locais["shopee"]),
    }


@public_router.post("/convite-seller/{token}/cadastro")
def concluir_cadastro(
    token: str,
    body: CadastroSellerIn,
    request: Request,
    db: Session = Depends(get_db),
):
    pular = bool(body.pular)
    dados = None if pular else validar_cadastro(body)
    if (body.website or "").strip():
        logger.warning("Honeypot preenchido no convite de seller; cadastro ignorado.")
        return {"ok": True, "nome": (dados or {}).get("nome") or ""}

    ip = _client_ip(request)
    try:
        convite = _carregar_convite(db, token, travar=True)
        owner = _owner_da_sub_base(db, convite.sub_base) if convite else None
        uso = _uso_do_fluxo(db, convite, body.uso_token) if convite else None
        _exigir_fluxo(db, convite, owner, uso)
        if uso is None or not uso.aceite_privacidade_em:
            raise HTTPException(422, "Aceite a Política de Privacidade para continuar.")
        if not uso.cobertura_confirmada_em:
            raise HTTPException(422, "Confirme a área de cobertura desta operação para continuar.")
        locais = _lojas_locais(db, convite.sub_base, _id_base_fluxo(convite, uso))
        if not (locais["ml"] or locais["shopee"]):
            raise HTTPException(422, "Autentique a loja antes de completar o cadastro.")

        id_base = _id_base_fluxo(convite, uso)
        if id_base is None:
            raise HTTPException(422, "Autentique a loja antes de completar o cadastro.")
        base = _seller_da_sub(db, convite.sub_base, int(id_base))
        if base is None:
            raise field_error(status.HTTP_410_GONE, None, MENSAGEM_CONVITE_INVALIDO["invalido"])
        from cobranca_seller_service import marcar_cobranca_seller

        marcar_cobranca_seller(base)
        if pular:
            uso.dados_pulado = True
            uso.id_base = int(base.id_base)
            _garantir_uso_token(uso)
            db.commit()
            db.refresh(uso)
            return {"ok": True, "nome": (base.base or "").strip(), "uso_token": uso.uso_token, "progresso": {"cadastro": True}}
        if dados["nome"] and (base.base or "").strip() != dados["nome"]:
            dup = db.scalar(
                select(BasePreco).where(
                    BasePreco.sub_base == convite.sub_base,
                    BasePreco.base == dados["nome"],
                    BasePreco.id_base != base.id_base,
                )
            )
            if dup:
                raise field_error(status.HTTP_409_CONFLICT, "nome", "Já existe um seller com este nome.")
            antigo = (base.base or "").strip()
            base.base = dados["nome"]
            if antigo:
                from base import _propagar_nome_base

                _propagar_nome_base(db, convite.sub_base, antigo, dados["nome"])
        if not base.ativo:
            base.ativo = True
        _upsert_dados(db, owner, int(base.id_base), dados)
        uso.id_base = int(base.id_base)
        uso.cadastro_em = _now()
        uso.dados_pulado = False
        _garantir_uso_token(uso)
        db.commit()
        db.refresh(uso)
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        db.rollback()
        raise field_error(status.HTTP_409_CONFLICT, None, "Não foi possível concluir o cadastro. Revise os dados.")
    except Exception:
        db.rollback()
        logger.exception("Erro no cadastro do seller por convite")
        raise field_error(status.HTTP_500_INTERNAL_SERVER_ERROR, None, "Erro ao salvar o cadastro. Tente novamente.")

    return {"ok": True, "nome": dados["nome"], "uso_token": uso.uso_token, "progresso": {"cadastro": True}}


@public_router.post("/convite-seller/{token}/oauth")
def iniciar_oauth(token: str, body: OauthIn, request: Request, db: Session = Depends(get_db)):
    canal = (body.canal or "").strip().lower()
    if canal not in ("ml", "shopee"):
        raise HTTPException(422, "Informe o canal: Mercado Livre ou Shopee.")
    convite = _carregar_convite(db, token)
    owner = _owner_da_sub_base(db, convite.sub_base) if convite else None
    uso = _uso_do_fluxo(db, convite, body.uso_token) if convite else None
    _exigir_fluxo(db, convite, owner, uso)
    if uso is None or not uso.aceite_privacidade_em:
        raise HTTPException(422, "Aceite a Política de Privacidade para continuar.")
    if not uso.cobertura_confirmada_em:
        raise HTTPException(422, "Confirme a área de cobertura desta operação para continuar.")

    id_base = _id_base_fluxo(convite, uso)
    locais = _lojas_locais(db, convite.sub_base, id_base)
    if (canal == "ml" and locais["ml"]) or (canal == "shopee" and locais["shopee"]):
        _marcar_lojas_locais(db, convite, uso)
        db.commit()
        return {"ja_autenticada": True, "canal": canal, "auth_url": None}

    from seller_onboarding_oauth import origem_inicio_oauth

    origem = origem_inicio_oauth(request.headers.get("origin"), request.headers.get("referer"))
    if not origem:
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "Não foi possível iniciar a autenticação. Tente novamente.",
        )
    state = novo_oauth_state()
    uso.oauth_state = state
    uso.retorno_origem = origem
    db.commit()
    if canal == "ml":
        from ml_int_routes import ml_int_connect

        data = ml_int_connect(state=state)
        return {"auth_url": data.get("auth_url"), "canal": "ml"}
    from shopee_routes import gerar_auth_url

    data = gerar_auth_url(state=state, redirect=False)
    return {"auth_url": data.get("auth_url"), "canal": "shopee"}


@public_router.post("/convite-seller/{token}/portal")
def criar_senha_portal(token: str, body: PortalSenhaIn, db: Session = Depends(get_db)):
    pular = bool(body.pular)
    senha = body.senha or ""
    if not pular:
        if not 8 <= len(senha) <= 72:
            raise field_error(422, "senha", "A senha precisa ter de 8 a 72 caracteres.")
        if senha_trivial(senha):
            raise field_error(422, "senha", "Escolha uma senha mais difícil de adivinhar.")
        if senha != (body.confirmar_senha or ""):
            raise field_error(422, "confirmar_senha", "As senhas não são iguais.")

    convite = _carregar_convite(db, token)
    owner = _owner_da_sub_base(db, convite.sub_base) if convite else None
    uso = _uso_do_fluxo(db, convite, body.uso_token) if convite else None
    _exigir_fluxo(db, convite, owner, uso)
    id_base = _id_base_fluxo(convite, uso)
    if uso is None or id_base is None:
        raise HTTPException(422, "Autentique a loja antes de criar a senha do portal.")
    if not uso.cobertura_confirmada_em:
        raise HTTPException(422, "Confirme a área de cobertura desta operação para continuar.")
    locais_portal = _lojas_locais(db, convite.sub_base, id_base)
    if not (locais_portal["ml"] or locais_portal["shopee"]):
        raise HTTPException(422, "Autentique a loja antes de criar a senha do portal.")
    dados = db.scalar(select(BaseSellerDados).where(BaseSellerDados.base_id == int(id_base)).limit(1))
    if not cadastro_progresso(uso, dados):
        raise HTTPException(422, "Complete ou pule os dados complementares antes do portal.")
    from clientes_modo import exigir_owner_trabalha_sellers

    exigir_owner_trabalha_sellers(owner)
    if pular:
        uso.portal_pulado = True
        db.commit()
        db.refresh(uso)
        return {"ok": True, "uso_token": uso.uso_token, "progresso": _progresso(db, convite, uso)}
    if uso.portal_criado:
        raise HTTPException(409, "A senha do portal já foi criada neste link. Entre pelo portal.")
    base = _seller_da_sub(db, convite.sub_base, int(id_base))
    if base is None or not base.ativo:
        raise HTTPException(422, "Seller indisponível neste link.")

    access = db.scalar(
        select(SellerPortalAccess).where(
            SellerPortalAccess.id_base == int(base.id_base),
            SellerPortalAccess.sub_base == convite.sub_base,
        ).order_by(SellerPortalAccess.id.desc())
    )
    login = f"s{int(base.id_base)}"
    if access is None:
        clash = db.scalar(select(SellerPortalAccess.id).where(SellerPortalAccess.login == login))
        if clash:
            login = f"s{int(base.id_base)}-{secrets.token_hex(2)}"
        access = SellerPortalAccess(
            sub_base=convite.sub_base,
            id_base=int(base.id_base),
            login=login,
            password_hash=get_password_hash(senha),
            ativo=True,
            must_change_password=False,
        )
        db.add(access)
    else:
        if access.ativo and not bool(access.must_change_password):
            raise HTTPException(409, "Este seller já tem senha no portal. Entre pelo portal.")
        access.password_hash = get_password_hash(senha)
        access.must_change_password = False
        access.ativo = True
        login = access.login
    uso.portal_criado = True
    db.commit()
    db.refresh(access)
    return {
        "login": login,
        "access_token": issue_seller_token(access),
        "token_type": "bearer",
        "must_change_password": False,
    }


# ============================================================
# Admin
# ============================================================


def _desativar(db: Session, sub_base: str, *, tipo: str, id_base: Optional[int] = None) -> None:
    stmt = select(SellerConvite).where(
        SellerConvite.sub_base == sub_base,
        SellerConvite.ativo.is_(True),
        SellerConvite.tipo == tipo,
    )
    if tipo == "seller":
        stmt = stmt.where(SellerConvite.id_base == id_base)
    for c in db.scalars(stmt):
        c.ativo = False
        c.oauth_state = None
    db.flush()


def _ativo(db: Session, sub_base: str, *, tipo: str, id_base: Optional[int] = None) -> Optional[SellerConvite]:
    stmt = (
        select(SellerConvite)
        .where(
            SellerConvite.sub_base == sub_base,
            SellerConvite.ativo.is_(True),
            SellerConvite.tipo == tipo,
        )
        .order_by(SellerConvite.id.desc())
        .limit(1)
    )
    if tipo == "seller":
        stmt = stmt.where(SellerConvite.id_base == id_base)
    return db.scalar(stmt)


@admin_router.get("")
def obter_autocadastro(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    owner = _admin_transportadora(db, current_user)
    sub = (owner.sub_base or "").strip()
    convite = _ativo(db, sub, tipo="autocadastro")
    return {
        "convite": _convite_out(convite, _usos(db, convite.id) if convite else 0),
        "nome_owner": nome_exibicao_owner(owner),
    }


@admin_router.post("", status_code=status.HTTP_201_CREATED)
def gerar_autocadastro(
    body: ConviteGerarIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    owner = _admin_transportadora(db, current_user)
    if not owner.ativo:
        raise HTTPException(403, "Owner desta sub_base está inativo.")
    sub = (owner.sub_base or "").strip()
    try:
        _desativar(db, sub, tipo="autocadastro")
        agora = _now()
        convite = SellerConvite(
            sub_base=sub,
            token=secrets.token_urlsafe(24),
            tipo="autocadastro",
            id_base=None,
            criado_por_user_id=getattr(current_user, "id", None),
            expira_em=agora + timedelta(days=body.validade_dias),
            limite_usos=body.limite_usos,
            ativo=True,
            created_at=agora,
        )
        db.add(convite)
        db.commit()
        db.refresh(convite)
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Outro link foi gerado ao mesmo tempo. Atualize a tela.")
    return {"convite": _convite_out(convite, 0), "nome_owner": nome_exibicao_owner(owner)}


@admin_router.delete("")
def revogar_autocadastro(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    owner = _admin_transportadora(db, current_user)
    _desativar(db, (owner.sub_base or "").strip(), tipo="autocadastro")
    db.commit()
    return {"ok": True}


@admin_router.get("/seller/{id_base}")
def obter_convite_seller(
    id_base: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    owner = _admin_transportadora(db, current_user)
    sub = (owner.sub_base or "").strip()
    base = _seller_da_sub(db, sub, id_base)
    if base is None:
        raise HTTPException(404, "Seller não encontrado.")
    convite = _ativo(db, sub, tipo="seller", id_base=id_base)
    return {"convite": _convite_out(convite, _usos(db, convite.id) if convite else 0), "seller_nome": base.base}


@admin_router.post("/seller/{id_base}", status_code=status.HTTP_201_CREATED)
def gerar_convite_seller(
    id_base: int,
    body: ConviteGerarIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    owner = _admin_transportadora(db, current_user)
    sub = (owner.sub_base or "").strip()
    base = _seller_da_sub(db, sub, id_base)
    if base is None:
        raise HTTPException(404, "Seller não encontrado.")
    try:
        _desativar(db, sub, tipo="seller", id_base=id_base)
        agora = _now()
        convite = SellerConvite(
            sub_base=sub,
            token=secrets.token_urlsafe(24),
            tipo="seller",
            id_base=int(id_base),
            criado_por_user_id=getattr(current_user, "id", None),
            expira_em=agora + timedelta(days=body.validade_dias),
            limite_usos=body.limite_usos if body.limite_usos is not None else 5,
            ativo=True,
            created_at=agora,
        )
        db.add(convite)
        db.commit()
        db.refresh(convite)
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Outro link foi gerado ao mesmo tempo. Atualize a tela.")
    return {"convite": _convite_out(convite, 0), "seller_nome": base.base}


@admin_router.delete("/seller/{id_base}")
def revogar_convite_seller(
    id_base: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    owner = _admin_transportadora(db, current_user)
    sub = (owner.sub_base or "").strip()
    if _seller_da_sub(db, sub, id_base) is None:
        raise HTTPException(404, "Seller não encontrado.")
    _desativar(db, sub, tipo="seller", id_base=id_base)
    db.commit()
    return {"ok": True}
