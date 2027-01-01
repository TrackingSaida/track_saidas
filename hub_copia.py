"""Cópia inequívoca do envio do Hub e transferência para a coletora.

A busca só copia com o código completo e um único hub_shipments.
Releitura no mesmo Owner reutiliza a Saida local.
"""
from __future__ import annotations

import logging
import secrets
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hub_coverage import cep_oito_digitos, faixa_valida
from hub_flags import hub_dois_owners_enabled
from hub_models import HubScanAudit, HubShipment, HubSubBaseVinculo
from hub_qr import extrair_qr_ml
from models import Owner, Saida, SaidaDetail, SaidaHistorico

logger = logging.getLogger("hub_copia")

STATUS_ENVIADO_SUB_BASE = "ENVIADO_SUB_BASE"
STATUS_RECEBIDO_TRANSPORTADORA = "RECEBIDO_TRANSPORTADORA"

EVENTO_COPIA = "hub_copia_envio"
EVENTO_TRANSFERENCIA = "hub_transferencia_recebida"

DETAIL_FIELDS = (
    "dest_nome",
    "dest_rua",
    "dest_numero",
    "dest_complemento",
    "dest_bairro",
    "dest_cidade",
    "dest_estado",
    "dest_cep",
    "dest_contato",
    "latitude",
    "longitude",
    "endereco_formatado",
    "endereco_origem",
    "coord_precision",
    "geocode_source",
    "geocode_score",
)


def regra_dois_owners_ativa() -> bool:
    return hub_dois_owners_enabled()


def status_recebido_transportadora(status: Optional[str]) -> bool:
    return (status or "").strip().upper() == STATUS_RECEBIDO_TRANSPORTADORA


def status_enviado_sub_base(status: Optional[str]) -> bool:
    return (status or "").strip().upper() == STATUS_ENVIADO_SUB_BASE


def _utcnow() -> datetime:
    return datetime.utcnow()


def _auditar(db: Session, sub_base: str, codigo: str, motivo: str) -> None:
    try:
        db.add(HubScanAudit(sub_base=sub_base, codigo=codigo, motivo=motivo[:200]))
        db.flush()
    except Exception:
        logger.exception("hub_copia_audit_failed")


def localizar_envio_unico(
    db: Session,
    codigo: str,
    qr_payload_raw: Optional[str] = None,
) -> Optional[HubShipment]:
    """Um envio só se o código (ou o id do QR) for completo e a contagem for 1."""
    if not regra_dois_owners_ativa():
        return None
    candidatos: list[str] = []
    bruto = (codigo or "").strip()
    if bruto:
        candidatos.append(bruto)
    qr = extrair_qr_ml(qr_payload_raw)
    sid = (qr.get("shipment_id") or "").strip()
    if sid and sid not in candidatos:
        candidatos.append(sid)

    encontrados: dict[int, HubShipment] = {}
    for chave in candidatos:
        por_tracking = list(
            db.scalars(select(HubShipment).where(HubShipment.tracking_code == chave)).all()
        )
        if len(por_tracking) > 1:
            return None
        if len(por_tracking) == 1:
            encontrados[int(por_tracking[0].id)] = por_tracking[0]
            continue
        por_ext = list(
            db.scalars(select(HubShipment).where(HubShipment.external_shipment_id == chave)).all()
        )
        if len(por_ext) > 1:
            return None
        if len(por_ext) == 1:
            encontrados[int(por_ext[0].id)] = por_ext[0]
    if len(encontrados) != 1:
        return None
    return next(iter(encontrados.values()))


def _detail_da_saida(db: Session, id_saida: Optional[int]) -> Optional[SaidaDetail]:
    if not id_saida:
        return None
    return db.scalar(
        select(SaidaDetail)
        .where(SaidaDetail.id_saida == id_saida)
        .order_by(SaidaDetail.id_detail.desc())
        .limit(1)
    )


def _campos_detail_fonte(db: Session, shipment: HubShipment, fonte: Optional[Saida]) -> dict[str, Any]:
    campos: dict[str, Any] = {}
    detail = _detail_da_saida(db, getattr(fonte, "id_saida", None) if fonte is not None else shipment.id_saida)
    if detail is not None:
        for nome in DETAIL_FIELDS:
            valor = getattr(detail, nome, None)
            if valor is not None and valor != "":
                campos[nome] = valor
    if not campos.get("dest_cep") and shipment.dest_cep:
        campos["dest_cep"] = shipment.dest_cep
    if not campos.get("dest_rua") and shipment.dest_endereco:
        campos["dest_rua"] = shipment.dest_endereco
        campos.setdefault("endereco_formatado", shipment.dest_endereco)
    return campos


def _fonte_sync(db: Session, shipment: HubShipment) -> Optional[Saida]:
    if shipment.id_saida:
        fonte = db.get(Saida, shipment.id_saida)
        if fonte is not None:
            return fonte
    if not shipment.owner_sub_base:
        return None
    codigo = (shipment.tracking_code or "").strip()
    if not codigo:
        return None
    return db.scalar(
        select(Saida)
        .where(Saida.sub_base == shipment.owner_sub_base, Saida.codigo == codigo)
        .order_by(Saida.id_saida.desc())
        .limit(1)
    )


def _saida_local(db: Session, sub_base: str, codigo: str) -> Optional[Saida]:
    codigo = (codigo or "").strip()
    if not codigo:
        return None
    return db.scalar(select(Saida).where(Saida.sub_base == sub_base, Saida.codigo == codigo))


def _saida_local_do_envio(
    db: Session,
    sub_base: str,
    codigo: str,
    shipment: Optional[HubShipment] = None,
) -> Optional[Saida]:
    local = _saida_local(db, sub_base, codigo)
    if local is not None:
        return local
    if shipment is None:
        return None
    tracking = (shipment.tracking_code or "").strip()
    if tracking and tracking != (codigo or "").strip():
        local = _saida_local(db, sub_base, tracking)
        if local is not None:
            return local
    return db.scalar(
        select(Saida).where(Saida.sub_base == sub_base, Saida.hub_shipment_id == shipment.id)
    )


def _anexar_envio_local(db: Session, local: Saida, shipment: HubShipment) -> Saida:
    """Se a coletora já tinha o código, completa ids e endereço sem recopiar status."""
    if local.hub_shipment_id is None:
        fonte = _fonte_sync(db, shipment)
        _aplicar_ids_marketplace(local, shipment, fonte)
        if _detail_da_saida(db, local.id_saida) is None:
            campos = _campos_detail_fonte(db, shipment, fonte)
            db.add(
                SaidaDetail(
                    id_saida=local.id_saida,
                    id_entregador=None,
                    status=str(local.status or ""),
                    **campos,
                )
            )
        db.flush()
    return local


def _aplicar_ids_marketplace(nova: Saida, shipment: HubShipment, fonte: Optional[Saida]) -> None:
    nova.hub_shipment_id = int(shipment.id)
    if fonte is not None:
        if fonte.ml_shipment_id is not None:
            nova.ml_shipment_id = fonte.ml_shipment_id
        if fonte.ml_order_id is not None:
            nova.ml_order_id = fonte.ml_order_id
        if fonte.ml_pack_id is not None:
            nova.ml_pack_id = fonte.ml_pack_id
        if fonte.shopee_order_sn:
            nova.shopee_order_sn = fonte.shopee_order_sn
        if fonte.data_venda is not None:
            nova.data_venda = fonte.data_venda
        if fonte.servico:
            nova.servico = fonte.servico
        return
    if shipment.provider == "mercado_livre" and str(shipment.external_shipment_id).isdigit():
        nova.ml_shipment_id = int(shipment.external_shipment_id)
        if shipment.external_order_id and str(shipment.external_order_id).isdigit():
            nova.ml_order_id = int(shipment.external_order_id)
        nova.servico = nova.servico or "Mercado Livre"
    elif shipment.provider == "shopee":
        nova.shopee_order_sn = shipment.external_order_id or shipment.external_shipment_id
        nova.servico = nova.servico or "Shopee"


def copiar_envio_para_tenant(
    db: Session,
    *,
    sub_base: str,
    codigo: str,
    status_inicial: str,
    username: Optional[str] = None,
    user_id: Optional[int] = None,
    base: Optional[str] = None,
    qr_payload_raw: Optional[str] = None,
    evento: str = EVENTO_COPIA,
) -> Optional[Saida]:
    """Cria a Saida local uma vez. Sem código único, devolve None e o fluxo atual segue."""
    if not regra_dois_owners_ativa():
        return None
    sub = (sub_base or "").strip()
    codigo_norm = (codigo or "").strip()
    if not sub or not codigo_norm:
        return None
    local = _saida_local(db, sub, codigo_norm)
    if local is not None:
        return local
    shipment = localizar_envio_unico(db, codigo_norm, qr_payload_raw)
    if shipment is None:
        _auditar(db, sub, codigo_norm, "copia_sem_envio_unico")
        return None
    if (shipment.owner_sub_base or "").strip() == sub:
        return None
    existente_hub = _saida_local_do_envio(db, sub, codigo_norm, shipment)
    if existente_hub is not None:
        return _anexar_envio_local(db, existente_hub, shipment)

    fonte = _fonte_sync(db, shipment)
    codigo_gravar = codigo_norm
    nova = Saida(
        sub_base=sub,
        username=username,
        codigo=codigo_gravar,
        servico=(fonte.servico if fonte is not None and fonte.servico else "Mercado Livre"),
        status=status_inicial,
        base=base,
    )
    _aplicar_ids_marketplace(nova, shipment, fonte)
    db.add(nova)
    db.flush()
    campos = _campos_detail_fonte(db, shipment, fonte)
    db.add(
        SaidaDetail(
            id_saida=nova.id_saida,
            id_entregador=None,
            status="Recebido da transportadora"
            if status_inicial == STATUS_RECEBIDO_TRANSPORTADORA
            else "Coletado"
            if status_inicial == "coletado"
            else "Na base"
            if str(status_inicial).upper() == "NA_BASE"
            else str(status_inicial),
            **campos,
        )
    )
    db.add(
        SaidaHistorico(
            id_saida=nova.id_saida,
            evento=evento,
            status_novo=status_inicial,
            user_id=user_id,
        )
    )
    db.flush()
    _auditar(db, sub, codigo_gravar, evento)
    return nova


def garantir_copia_leitura(
    db: Session,
    *,
    sub_base: str,
    codigo: str,
    saida_local: Optional[Saida],
    status_inicial: str,
    username: Optional[str] = None,
    user_id: Optional[int] = None,
    qr_payload_raw: Optional[str] = None,
    base: Optional[str] = None,
) -> Optional[Saida]:
    if saida_local is not None:
        return saida_local
    return copiar_envio_para_tenant(
        db,
        sub_base=sub_base,
        codigo=codigo,
        status_inicial=status_inicial,
        username=username,
        user_id=user_id,
        base=base,
        qr_payload_raw=qr_payload_raw,
        evento=EVENTO_COPIA,
    )


def _cep_na_cobertura(vinculo: HubSubBaseVinculo, cep: Optional[str]) -> bool:
    inicio = (vinculo.cep_inicio or "").strip()
    fim = (vinculo.cep_fim or "").strip()
    if not inicio and not fim:
        return True
    faixa = faixa_valida(inicio or fim, fim or inicio)
    cep_n = cep_oito_digitos(cep)
    if faixa is None or cep_n is None:
        return False
    return faixa[0] <= cep_n <= faixa[1]


def vinculo_ativo_da_origem(db: Session, origem_sub_base: str, vinculo_id: int) -> Optional[HubSubBaseVinculo]:
    row = db.get(HubSubBaseVinculo, vinculo_id)
    if row is None:
        return None
    if (row.origem_sub_base or "").strip() != (origem_sub_base or "").strip():
        return None
    if (row.status or "").strip() != "ativo" or not (row.dest_sub_base or "").strip():
        return None
    return row


def transferir_para_sub_base(
    db: Session,
    *,
    saida_origem: Saida,
    vinculo: HubSubBaseVinculo,
    user_id: Optional[int] = None,
) -> Optional[Saida]:
    """Cria a Saida da coletora uma vez. Não remove o pacote da transportadora."""
    if not regra_dois_owners_ativa():
        return None
    dest = (vinculo.dest_sub_base or "").strip()
    if not dest:
        return None
    codigo = (saida_origem.codigo or "").strip()
    if not codigo:
        return None
    shipment = None
    if saida_origem.hub_shipment_id:
        shipment = db.get(HubShipment, saida_origem.hub_shipment_id)
    if shipment is None:
        shipment = localizar_envio_unico(db, codigo)
    if shipment is None:
        tracking = (saida_origem.codigo or "").strip()
        shipment = localizar_envio_unico(db, tracking)
    if shipment is None:
        _auditar(db, dest, codigo, "transferencia_sem_envio_unico")
        return None

    local = _saida_local_do_envio(db, dest, codigo, shipment)
    if local is not None:
        return _anexar_envio_local(db, local, shipment)

    detail = _detail_da_saida(db, saida_origem.id_saida)
    cep = getattr(detail, "dest_cep", None) if detail is not None else shipment.dest_cep
    if not _cep_na_cobertura(vinculo, cep):
        _auditar(db, dest, codigo, "transferencia_fora_cobertura")
        return None

    nova = copiar_envio_para_tenant(
        db,
        sub_base=dest,
        codigo=codigo,
        status_inicial=STATUS_RECEBIDO_TRANSPORTADORA,
        username=None,
        user_id=user_id,
        base=None,
        evento=EVENTO_TRANSFERENCIA,
    )
    return nova


def comprovante_entrega_presente(db: Session, saida: Saida) -> bool:
    """Entrega com foto na própria Saida. Foto de ocorrência não conta."""
    if (saida.status or "").strip().lower() != "entregue":
        return False
    detail = _detail_da_saida(db, saida.id_saida)
    if detail is None:
        return False
    return bool((detail.foto_url or "").strip())


def visao_prova_coletora(db: Session, saida: Saida, owner: Optional[Owner]) -> Optional[dict[str, Any]]:
    """Só o fato da entrega com comprovante. Não devolve foto nem status do outro tenant na linha local."""
    if owner is None or not bool(getattr(owner, "ver_prova_entrega_coletora", False)):
        return None
    if not regra_dois_owners_ativa():
        return None
    hid = getattr(saida, "hub_shipment_id", None)
    if not hid:
        return None
    destinos = {
        (row.dest_sub_base or "").strip()
        for row in db.scalars(
            select(HubSubBaseVinculo).where(
                HubSubBaseVinculo.origem_sub_base == (saida.sub_base or "").strip(),
                HubSubBaseVinculo.status == "ativo",
            )
        ).all()
        if (row.dest_sub_base or "").strip()
    }
    if not destinos:
        return {"entregue_com_comprovante": False, "label": None}
    outras = list(
        db.scalars(
            select(Saida).where(
                Saida.hub_shipment_id == hid,
                Saida.sub_base.in_(destinos),
            )
        ).all()
    )
    for outra in outras:
        if comprovante_entrega_presente(db, outra):
            return {
                "entregue_com_comprovante": True,
                "label": "A coletora registrou entrega com comprovante.",
            }
    return {"entregue_com_comprovante": False, "label": None}


def gerar_token_vinculo() -> str:
    return secrets.token_urlsafe(24)


def owners_do_pacote(db: Session, codigo: str) -> dict[str, Any]:
    """ROOT: Owner do sync e Owners que leram ou receberam o código."""
    bruto = (codigo or "").strip()
    shipment = localizar_envio_unico(db, bruto)
    if shipment is None:
        # ROOT pode consultar mesmo ambíguo, sem copiar; lista vazia se não for único.
        rows = list(db.scalars(select(HubShipment).where(HubShipment.tracking_code == bruto)).all())
        if len(rows) != 1 and bruto.isdigit():
            rows = list(
                db.scalars(select(HubShipment).where(HubShipment.external_shipment_id == bruto)).all()
            )
        if len(rows) != 1:
            return {
                "codigo": bruto,
                "encontrado": False,
                "ambiguo": len(rows) > 1,
                "owner_sync": None,
                "owners": [],
            }
        shipment = rows[0]
    saidas = list(
        db.scalars(select(Saida).where(Saida.hub_shipment_id == shipment.id).order_by(Saida.id_saida.asc())).all()
    )
    owners = []
    vistos = set()
    for s in saidas:
        sub = (s.sub_base or "").strip()
        if not sub or sub in vistos:
            continue
        vistos.add(sub)
        owners.append(
            {
                "sub_base": sub,
                "id_saida": int(s.id_saida),
                "status": s.status,
                "origem": "sync" if sub == (shipment.owner_sub_base or "").strip() else "leitura_ou_transferencia",
            }
        )
    return {
        "codigo": shipment.tracking_code or bruto,
        "encontrado": True,
        "ambiguo": False,
        "hub_shipment_id": int(shipment.id),
        "owner_sync": shipment.owner_sub_base,
        "owners": owners,
    }


def contar_envios_por_codigo(db: Session, codigo: str) -> int:
    bruto = (codigo or "").strip()
    if not bruto:
        return 0
    n = db.scalar(select(func.count()).select_from(HubShipment).where(HubShipment.tracking_code == bruto))
    if int(n or 0) > 0:
        return int(n or 0)
    n2 = db.scalar(
        select(func.count()).select_from(HubShipment).where(HubShipment.external_shipment_id == bruto)
    )
    return int(n2 or 0)
