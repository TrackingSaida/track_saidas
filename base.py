# base.py
from __future__ import annotations

from typing import Optional, List, Dict, Any
from fastapi import APIRouter, Depends, HTTPException, status, Query, UploadFile, File
from fastapi.responses import Response
from pydantic import BaseModel, Field, ConfigDict, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from db import get_db
from auth import get_current_user
from models import (  # classe do models.py com __tablename__ = "base"
    BaseFechamento,
    BasePreco,
    BaseSellerDados,
    Coleta,
    ColetaLeituraRemocao,
    MLConexao,
    MotoboySubBase,
    Owner,
    Saida,
    SaidaHistorico,
    ShopeeToken,
    User,
)
from base_import_service import (
    MODELO_FILENAME,
    XLSX_MEDIA_TYPE,
    confirmar_importacao,
    gerar_modelo_xlsx,
    preview_importacao,
)
from fechamento_base_ciclo_pure import normalizar_periodo_fechamento, renome_fechamento_bloqueado

router = APIRouter(prefix="/base", tags=["Base"])

_TABELAS_NOME_BASE = (Coleta, Saida, BaseFechamento, ColetaLeituraRemocao)


def _chave_nome_base(nome: Optional[str]) -> str:
    return (nome or "").strip().upper()


def _bloquear_se_fechamento_coincide(db: Session, sub_base: str, nome_antigo: str, nome_novo: str) -> None:
    """O nome novo já tem fechamento no mesmo período do nome antigo."""
    chave_antiga = _chave_nome_base(nome_antigo)
    chave_nova = _chave_nome_base(nome_novo)
    if not chave_antiga:
        return

    def _periodos(chave: str) -> list:
        linhas = db.execute(
            select(BaseFechamento.periodo_inicio, BaseFechamento.periodo_fim).where(
                BaseFechamento.sub_base == sub_base,
                func.upper(func.trim(BaseFechamento.base)) == chave,
            )
        ).all()
        return [(inicio, fim) for inicio, fim in linhas]

    if renome_fechamento_bloqueado(
        _periodos(chave_antiga),
        [] if chave_antiga == chave_nova else _periodos(chave_nova),
        chave_antiga == chave_nova,
    ):
        raise HTTPException(
            status_code=409,
            detail="Já existe fechamento com esse nome neste período. Escolha outro nome.",
        )


def _propagar_nome_base(db: Session, sub_base: str, nome_antigo: str, nome_novo: str) -> None:
    """Coletas, saídas e fechamentos guardam o nome em texto. Sem isso a tela mostra as duas linhas."""
    antigo = (nome_antigo or "").strip()
    novo = (nome_novo or "").strip()
    if not antigo or not novo or antigo == novo:
        return
    chave = antigo.upper()
    for model in _TABELAS_NOME_BASE:
        db.execute(
            update(model)
            .where(
                model.sub_base == sub_base,
                func.upper(func.trim(model.base)) == chave,
            )
            .values(base=novo)
        )
    from cobranca_dual_pure import renomear_payload_transferencia

    padrao = antigo.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    historicos = db.scalars(
        select(SaidaHistorico)
        .join(Saida, Saida.id_saida == SaidaHistorico.id_saida)
        .where(
            Saida.sub_base == sub_base,
            SaidaHistorico.evento == "base_transferida",
            SaidaHistorico.payload.is_not(None),
            SaidaHistorico.payload.ilike(f"%{padrao}%", escape="\\"),
        )
    ).all()
    for hist in historicos:
        atualizado = renomear_payload_transferencia(hist.payload, antigo, novo)
        if atualizado is not None:
            hist.payload = atualizado

# =========================
# Schemas
# =========================
class BaseCreate(BaseModel):
    base: Optional[str] = None
    shopee: float = Field(default=0, ge=0)
    ml: float = Field(default=0, ge=0)
    avulso: float = Field(default=0, ge=0)
    # novo: toggle opcional; se não vier, usamos False (segue server_default)
    ativo: Optional[bool] = None
    dias_coleta: List[int] = Field(default_factory=lambda: [1, 2, 3, 4, 5, 6])
    agenda_coleta_confirmada: bool = False
    periodo_fechamento: Optional[str] = None
    entrega_pedidos: Optional[bool] = None
    cobranca_seller: Optional[bool] = None

    @field_validator("dias_coleta")
    @classmethod
    def validar_dias_coleta(cls, value: List[int]) -> List[int]:
        dias = sorted(set(value))
        if not dias or any(dia < 1 or dia > 7 for dia in dias):
            raise ValueError("dias_coleta deve conter dias ISO entre 1 e 7")
        return dias

    @field_validator("periodo_fechamento")
    @classmethod
    def validar_periodo_fechamento(cls, value: Optional[str]) -> Optional[str]:
        try:
            return normalizar_periodo_fechamento(value)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc

    model_config = ConfigDict(from_attributes=True)

class BaseOut(BaseModel):
    id_base: int
    base: Optional[str]
    sub_base: Optional[str]
    username: Optional[str]
    shopee: float
    ml: float
    avulso: float
    # novo: expor status
    ativo: bool
    dias_coleta: List[int]
    agenda_coleta_confirmada: bool
    periodo_fechamento: Optional[str] = None
    # Endereço cadastrado em base_seller_dados (opcional; aditivo)
    endereco_completo: Optional[str] = None
    # Contas Mercado Livre vinculadas (ml_conexoes.id_base); aditivo, só leitura
    ml_contas: List[Dict[str, Any]] = Field(default_factory=list)
    # Contas Shopee vinculadas (shopee_tokens.id_base); aditivo, só leitura
    shopee_contas: List[Dict[str, Any]] = Field(default_factory=list)
    entrega_pedidos: bool = False
    tem_autenticacao: bool = False
    cobranca_seller: bool = False
    model_config = ConfigDict(from_attributes=True)

class BaseUpdate(BaseModel):
    base: Optional[str] = None
    shopee: Optional[float] = Field(default=None, ge=0)
    ml: Optional[float]     = Field(default=None, ge=0)
    avulso: Optional[float] = Field(default=None, ge=0)
    # novo: permitir alterar status
    ativo: Optional[bool]   = None
    dias_coleta: Optional[List[int]] = None
    agenda_coleta_confirmada: Optional[bool] = None
    periodo_fechamento: Optional[str] = None
    entrega_pedidos: Optional[bool] = None
    cobranca_seller: Optional[bool] = None

    @field_validator("dias_coleta")
    @classmethod
    def validar_dias_coleta(cls, value: Optional[List[int]]) -> Optional[List[int]]:
        if value is None:
            return value
        dias = sorted(set(value))
        if not dias or any(dia < 1 or dia > 7 for dia in dias):
            raise ValueError("dias_coleta deve conter dias ISO entre 1 e 7")
        return dias

    @field_validator("periodo_fechamento")
    @classmethod
    def validar_periodo_fechamento(cls, value: Optional[str]) -> Optional[str]:
        try:
            return normalizar_periodo_fechamento(value)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc

    model_config = ConfigDict(from_attributes=True)


class BaseImportConfirmIn(BaseModel):
    linhas: List[Dict[str, Any]] = Field(default_factory=list)

# =========================
# Helper
# =========================
def _resolve_user_sub_base(db: Session, current_user: User) -> str:
    # Preferir claim da sessão (JWT) — crítico para root com sub_base selecionada no login.
    # Motoboy (role=4): só aceita claim se estiver vinculada em MotoboySubBase (anti cross-tenant).
    token_sub_base = (getattr(current_user, "sub_base", None) or "").strip()
    role = getattr(current_user, "role", None)
    try:
        role_int = int(role) if role is not None and role != "" else None
    except (TypeError, ValueError):
        role_int = None

    if token_sub_base and role_int == 4:
        motoboy_id = getattr(current_user, "motoboy_id", None)
        if motoboy_id is not None:
            vinculado = db.scalar(
                select(MotoboySubBase.id).where(
                    MotoboySubBase.motoboy_id == int(motoboy_id),
                    MotoboySubBase.sub_base == token_sub_base,
                    MotoboySubBase.ativo.is_(True),
                )
            )
            if vinculado:
                return token_sub_base
        # Claim inválida/fora do vínculo: não vazar outro tenant — cai no fallback seguro
    elif token_sub_base:
        return token_sub_base

    user_id = getattr(current_user, "id", None)
    if role_int == 4 and user_id is not None:
        # Fallback motoboy: só vínculos ativos (nunca users.sub_base stale de outro tenant)
        from models import Motoboy

        motoboy = db.scalar(select(Motoboy).where(Motoboy.user_id == int(user_id)))
        if motoboy:
            rows = db.scalars(
                select(MotoboySubBase.sub_base).where(
                    MotoboySubBase.motoboy_id == motoboy.id_motoboy,
                    MotoboySubBase.ativo.is_(True),
                )
            ).all()
            sub_bases = sorted({(s or "").strip() for s in rows if (s or "").strip()})
            preferred = (getattr(current_user, "sub_base", None) or "").strip()
            if preferred and preferred in sub_bases:
                return preferred
            u = db.get(User, user_id)
            db_pref = (getattr(u, "sub_base", None) or "").strip() if u else ""
            if db_pref and db_pref in sub_bases:
                return db_pref
            if len(sub_bases) == 1:
                return sub_bases[0]
        raise HTTPException(status_code=401, detail="Usuário sem 'sub_base' válida vinculada.")

    if user_id is not None:
        u = db.get(User, user_id)
        if u and getattr(u, "sub_base", None):
            return u.sub_base
    email = getattr(current_user, "email", None)
    if email:
        u = db.scalars(select(User).where(User.email == email)).first()
        if u and getattr(u, "sub_base", None):
            return u.sub_base
    username = getattr(current_user, "username", None)
    if username:
        u = db.scalars(select(User).where(User.username == username)).first()
        if u and getattr(u, "sub_base", None):
            return u.sub_base
    raise HTTPException(status_code=401, detail="Usuário sem 'sub_base' definida em 'users'.")


def _format_endereco_seller(seller: BaseSellerDados) -> Optional[str]:
    """Monta endereço corrido a partir de base_seller_dados (campos vazios são omitidos)."""
    partes: List[str] = []
    if seller.rua:
        rua_num = str(seller.rua).strip()
        if seller.numero:
            rua_num = f"{rua_num}, {str(seller.numero).strip()}"
        partes.append(rua_num)
    if seller.complemento:
        partes.append(str(seller.complemento).strip())
    bairro_cidade: List[str] = []
    if seller.bairro:
        bairro_cidade.append(str(seller.bairro).strip())
    if seller.cidade:
        bairro_cidade.append(str(seller.cidade).strip())
    if bairro_cidade:
        partes.append(" - ".join(bairro_cidade))
    uf_cep: List[str] = []
    if seller.estado:
        uf_cep.append(str(seller.estado).strip())
    if seller.cep:
        uf_cep.append(str(seller.cep).strip())
    if uf_cep:
        partes.append(" ".join(uf_cep))
    texto = ", ".join([p for p in partes if p])
    return texto or None


def _periodo_lido(valor: Optional[str]) -> Optional[str]:
    try:
        return normalizar_periodo_fechamento(valor)
    except ValueError:
        return None


def _base_to_out(
    obj: BasePreco,
    endereco_completo: Optional[str] = None,
    ml_contas: Optional[List[Dict[str, Any]]] = None,
    shopee_contas: Optional[List[Dict[str, Any]]] = None,
    tem_autenticacao: bool = False,
) -> BaseOut:
    return BaseOut(
        ml_contas=ml_contas or [],
        shopee_contas=shopee_contas or [],
        id_base=obj.id_base,
        base=obj.base,
        sub_base=obj.sub_base,
        username=obj.username,
        shopee=float(obj.shopee or 0),
        ml=float(obj.ml or 0),
        avulso=float(obj.avulso or 0),
        ativo=bool(obj.ativo),
        dias_coleta=list(obj.dias_coleta or []),
        agenda_coleta_confirmada=bool(obj.agenda_coleta_confirmada),
        periodo_fechamento=_periodo_lido(getattr(obj, "periodo_fechamento", None)),
        endereco_completo=endereco_completo,
        entrega_pedidos=bool(getattr(obj, "entrega_pedidos", False)),
        tem_autenticacao=bool(tem_autenticacao),
        cobranca_seller=bool(getattr(obj, "cobranca_seller", False)),
    )


def _enderecos_por_base_ids(db: Session, base_ids: List[int]) -> Dict[int, str]:
    if not base_ids:
        return {}
    rows = db.scalars(
        select(BaseSellerDados).where(BaseSellerDados.base_id.in_(base_ids))
    ).all()
    out: Dict[int, str] = {}
    for seller in rows:
        if seller.base_id is None:
            continue
        texto = _format_endereco_seller(seller)
        if texto:
            out[int(seller.base_id)] = texto
    return out


def _ml_contas_por_base_ids(db: Session, sub_base: str, base_ids: List[int]) -> Dict[int, List[Dict[str, Any]]]:
    if not base_ids:
        return {}
    rows = db.scalars(
        select(MLConexao)
        .where(MLConexao.sub_base == sub_base, MLConexao.id_base.in_(base_ids))
        .order_by(MLConexao.user_nickname_ml)
    ).all()
    out: Dict[int, List[Dict[str, Any]]] = {}
    vistos: set = set()
    for c in rows:
        if c.user_id_ml in vistos:
            continue
        vistos.add(c.user_id_ml)
        out.setdefault(int(c.id_base), []).append(
            {"user_id_ml": c.user_id_ml, "nickname": c.user_nickname_ml}
        )
    return out


def _shopee_contas_por_base_ids(db: Session, sub_base: str, base_ids: List[int]) -> Dict[int, List[Dict[str, Any]]]:
    if not base_ids:
        return {}
    rows = db.scalars(
        select(ShopeeToken)
        .where(ShopeeToken.sub_base == sub_base, ShopeeToken.id_base.in_(base_ids))
        .order_by(ShopeeToken.shop_name)
    ).all()
    out: Dict[int, List[Dict[str, Any]]] = {}
    vistos: set = set()
    for token in rows:
        if token.shop_id in vistos:
            continue
        vistos.add(token.shop_id)
        out.setdefault(int(token.id_base), []).append(
            {"shop_id": token.shop_id, "shop_name": token.shop_name}
        )
    return out

# =========================
# POST /base
# =========================
@router.post("/", status_code=status.HTTP_201_CREATED)
def criar_precos_base(
    payload: BaseCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    sub_base_user = _resolve_user_sub_base(db, current_user)
    from clientes_modo import owner_trabalha_com_sellers

    owner = db.scalar(select(Owner).where(Owner.sub_base == sub_base_user).limit(1))
    nome = (payload.base or "").strip() or None
    if not nome and not owner_trabalha_com_sellers(owner):
        raise HTTPException(status_code=400, detail="O campo 'base' não pode ficar vazio.")

    if nome:
        dup = db.scalars(
            select(BasePreco).where(
                BasePreco.sub_base == sub_base_user,
                BasePreco.base == nome
            )
        ).first()
        if dup:
            raise HTTPException(
                status_code=409,
                detail="Já existe um registro de preços para essa 'base' nesta sub_base."
            )

    # Criar objeto se não houver duplicidade
    obj = BasePreco(
        base=nome,
        sub_base=sub_base_user,
        username=getattr(current_user, "username", None),
        shopee=payload.shopee,
        ml=payload.ml,
        avulso=payload.avulso,
        ativo=bool(payload.ativo) if payload.ativo is not None else True,
        dias_coleta=payload.dias_coleta,
        agenda_coleta_confirmada=bool(payload.agenda_coleta_confirmada),
        periodo_fechamento=payload.periodo_fechamento,
        entrega_pedidos=False,
        cobranca_seller=False,
    )

    db.add(obj)
    db.flush()
    if not (obj.base or "").strip():
        obj.base = f"Seller {int(obj.id_base)}"
    from cobranca_seller_service import aplicar_cobranca_seller, padrao_cobranca_seller_ao_criar

    if payload.cobranca_seller is True:
        aplicar_cobranca_seller(db, owner=owner, base=obj, cobranca_seller=True)
    elif padrao_cobranca_seller_ao_criar(owner):
        obj.cobranca_seller = True
    if payload.entrega_pedidos:
        from base_parceira_service import aplicar_entrega_pedidos

        aplicar_entrega_pedidos(db, owner=owner, base=obj, entrega_pedidos=True)
    db.commit()
    db.refresh(obj)

    return {"ok": True, "action": "created", "id_base": obj.id_base}

# =========================
# GET /base/
# =========================
@router.get("/", response_model=List[BaseOut])
def list_bases(
    q: Optional[str] = Query(None, description="Filtro por texto em 'base' (contém)"),
    status_flag: Optional[str] = Query(
        "todos",
        alias="status",
        description="Filtrar por status: ativo, inativo ou todos"
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    sub_base_user = _resolve_user_sub_base(db, current_user)

    stmt = select(BasePreco).where(BasePreco.sub_base == sub_base_user)

    if q:
        stmt = stmt.where(BasePreco.base.ilike(f"%{q.strip()}%"))

    # novo: filtro por ativo/inativo (opcional)
    if status_flag == "ativo":
        stmt = stmt.where(BasePreco.ativo.is_(True))
    elif status_flag in ("inativo", "inativos"):
        stmt = stmt.where(BasePreco.ativo.is_(False))
    # "todos" mantém sem filtro

    stmt = stmt.order_by(BasePreco.base)
    rows = db.scalars(stmt).all()
    ids = [int(r.id_base) for r in rows]
    enderecos = _enderecos_por_base_ids(db, ids)
    ml_contas = _ml_contas_por_base_ids(db, sub_base_user, ids)
    shopee_contas = _shopee_contas_por_base_ids(db, sub_base_user, ids)
    from base_parceira_service import ids_base_autenticados

    autenticados = ids_base_autenticados(db, sub_base_user, ids)
    return [
        _base_to_out(
            r,
            enderecos.get(int(r.id_base)),
            ml_contas.get(int(r.id_base)),
            shopee_contas.get(int(r.id_base)),
            tem_autenticacao=int(r.id_base) in autenticados,
        )
        for r in rows
    ]


# =========================
# Importação em massa (PRD-002) — rotas estáticas antes de /{id_base}
# =========================
@router.get("/import/modelo")
def baixar_modelo_import_bases(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # Garante sessão válida / sub_base (mesmo escopo do create)
    _resolve_user_sub_base(db, current_user)
    content = gerar_modelo_xlsx()
    return Response(
        content=content,
        media_type=XLSX_MEDIA_TYPE,
        headers={
            "Content-Disposition": f'attachment; filename="{MODELO_FILENAME}"',
        },
    )


@router.post("/import/preview")
async def preview_import_bases(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    sub_base_user = _resolve_user_sub_base(db, current_user)
    filename = (file.filename or "").lower()
    if filename and not filename.endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="Envie um arquivo .xlsx.")
    content = await file.read()
    return preview_importacao(db, sub_base_user, content)


@router.post("/import/confirmar")
def confirmar_import_bases(
    body: BaseImportConfirmIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    sub_base_user = _resolve_user_sub_base(db, current_user)
    return confirmar_importacao(db, sub_base_user, current_user, body.linhas)


# =========================
# GET /base/{id_base}
# =========================
@router.get("/{id_base}", response_model=BaseOut)
def get_base(
    id_base: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    sub_base_user = _resolve_user_sub_base(db, current_user)
    obj = db.get(BasePreco, id_base)
    if not obj or obj.sub_base != sub_base_user:
        raise HTTPException(status_code=404, detail="Não encontrado")
    enderecos = _enderecos_por_base_ids(db, [int(obj.id_base)])
    ml_contas = _ml_contas_por_base_ids(db, sub_base_user, [int(obj.id_base)])
    shopee_contas = _shopee_contas_por_base_ids(db, sub_base_user, [int(obj.id_base)])
    from base_parceira_service import base_tem_autenticacao

    return _base_to_out(
        obj,
        enderecos.get(int(obj.id_base)),
        ml_contas.get(int(obj.id_base)),
        shopee_contas.get(int(obj.id_base)),
        tem_autenticacao=base_tem_autenticacao(db, sub_base_user, int(obj.id_base)),
    )

# =========================
# PATCH /base/{id_base}
# =========================
@router.patch("/{id_base}", response_model=BaseOut)
def patch_base(
    id_base: int,
    body: BaseUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    sub_base_user = _resolve_user_sub_base(db, current_user)
    obj = db.get(BasePreco, id_base)
    if not obj or obj.sub_base != sub_base_user:
        raise HTTPException(status_code=404, detail="Não encontrado")

    # Renomear "base" (opcional). O nome também vive nas coletas e nos fechamentos.
    if body.base is not None:
        new_base = (body.base or "").strip()
        from clientes_modo import owner_trabalha_com_sellers

        owner = db.scalar(select(Owner).where(Owner.sub_base == sub_base_user).limit(1))
        if not new_base and not owner_trabalha_com_sellers(owner):
            raise HTTPException(status_code=400, detail="O campo 'base' não pode ficar vazio.")
        old_base = (obj.base or "").strip()
        if new_base and new_base != old_base:
            dup = db.scalars(
                select(BasePreco).where(
                    BasePreco.sub_base == sub_base_user,
                    func.upper(func.trim(BasePreco.base)) == new_base.upper(),
                    BasePreco.id_base != obj.id_base,
                )
            ).first()
            if dup:
                raise HTTPException(
                    status_code=409,
                    detail="Já existe um registro de preços para essa 'base' nesta sub_base."
                )
            _bloquear_se_fechamento_coincide(db, sub_base_user, old_base, new_base)
            obj.base = new_base
            _propagar_nome_base(db, sub_base_user, old_base, new_base)
        elif not new_base:
            obj.base = f"Seller {int(obj.id_base)}"

    # Atualizações parciais de preço
    if body.shopee is not None:
        obj.shopee = float(body.shopee)
    if body.ml is not None:
        obj.ml = float(body.ml)
    if body.avulso is not None:
        obj.avulso = float(body.avulso)

    # novo: toggle de status
    if body.ativo is not None:
        obj.ativo = bool(body.ativo)

    if body.dias_coleta is not None:
        obj.dias_coleta = body.dias_coleta
    if body.agenda_coleta_confirmada is not None:
        obj.agenda_coleta_confirmada = bool(body.agenda_coleta_confirmada)
    if "periodo_fechamento" in body.model_fields_set:
        obj.periodo_fechamento = body.periodo_fechamento
    if body.entrega_pedidos is not None:
        from base_parceira_service import aplicar_entrega_pedidos, owner_da_sub_base

        aplicar_entrega_pedidos(
            db,
            owner=owner_da_sub_base(db, sub_base_user),
            base=obj,
            entrega_pedidos=bool(body.entrega_pedidos),
        )
    if body.cobranca_seller is not None:
        from cobranca_seller_service import aplicar_cobranca_seller
        from base_parceira_service import owner_da_sub_base

        aplicar_cobranca_seller(
            db,
            owner=owner_da_sub_base(db, sub_base_user),
            base=obj,
            cobranca_seller=bool(body.cobranca_seller),
        )

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Já existe fechamento com esse nome neste período. Escolha outro nome.",
        )
    db.refresh(obj)
    enderecos = _enderecos_por_base_ids(db, [int(obj.id_base)])
    ml_contas = _ml_contas_por_base_ids(db, sub_base_user, [int(obj.id_base)])
    shopee_contas = _shopee_contas_por_base_ids(db, sub_base_user, [int(obj.id_base)])
    from base_parceira_service import base_tem_autenticacao

    return _base_to_out(
        obj,
        enderecos.get(int(obj.id_base)),
        ml_contas.get(int(obj.id_base)),
        shopee_contas.get(int(obj.id_base)),
        tem_autenticacao=base_tem_autenticacao(db, sub_base_user, int(obj.id_base)),
    )

# =========================
# DELETE /base/{id_base}
# =========================
@router.delete("/{id_base}", status_code=status.HTTP_204_NO_CONTENT)
def delete_base(
    id_base: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    sub_base_user = _resolve_user_sub_base(db, current_user)
    obj = db.get(BasePreco, id_base)
    if not obj or obj.sub_base != sub_base_user:
        raise HTTPException(status_code=404, detail="Não encontrado")
    from models import BaseRepasseFechamento

    tem_repasse = db.scalar(
        select(Saida.id_saida)
        .where(Saida.sub_base == sub_base_user, Saida.repasse_base_id == int(id_base))
        .limit(1)
    )
    tem_fechamento_repasse = db.scalar(
        select(BaseRepasseFechamento.id_fechamento)
        .where(
            BaseRepasseFechamento.sub_base == sub_base_user,
            BaseRepasseFechamento.id_base == int(id_base),
        )
        .limit(1)
    )
    if tem_repasse is not None or tem_fechamento_repasse is not None:
        raise HTTPException(
            status_code=409,
            detail="Esta base tem volume ou fechamento de repasse e não pode ser excluída.",
        )
    db.delete(obj)
    db.commit()
    return
