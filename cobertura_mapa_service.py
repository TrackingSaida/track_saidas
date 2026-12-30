"""Mapa de cobertura da transportadora: marca região e grava prefixos sem apagar manuais."""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from cobertura_cep_service import listar_cobertura_estruturada, normalize_prefixo
from cobertura_mapa_catalogo import catalogo_por_codigo, catalogo_regioes
from models import CoberturaCepPrefixo, CoberturaMapaRegiao, CoberturaRegiao


def garantir_catalogo(db: Session) -> None:
    existentes = {
        (row.codigo or "").strip()
        for row in db.scalars(select(CoberturaMapaRegiao)).all()
    }
    for item in catalogo_regioes():
        if item["codigo"] in existentes:
            continue
        db.add(
            CoberturaMapaRegiao(
                codigo=item["codigo"],
                nome=item["nome"],
                municipio=item["municipio"],
                grupo=item["grupo"],
                prefixos=",".join(item["prefixos"]),
                svg_x=item["svg_x"],
                svg_y=item["svg_y"],
                svg_w=item["svg_w"],
                svg_h=item["svg_h"],
                ativo=True,
            )
        )
    db.flush()


def _prefixos_item(item: dict[str, Any]) -> list[str]:
    return [normalize_prefixo(p) for p in item.get("prefixos") or [] if normalize_prefixo(p)]


def _prefixos_atuais(estrutura: dict[str, Any]) -> set[str]:
    atuais: set[str] = set()
    for reg in estrutura.get("regioes") or []:
        atuais.update(normalize_prefixo(p) for p in reg.get("prefixos") or [])
    atuais.update(normalize_prefixo(p) for p in estrutura.get("prefixos_sem_regiao") or [])
    return {p for p in atuais if p}


def listar_mapa(db: Session, sub_base: str) -> dict[str, Any]:
    garantir_catalogo(db)
    estrutura = listar_cobertura_estruturada(db, sub_base)
    atuais = _prefixos_atuais(estrutura)
    regioes = []
    for item in catalogo_regioes():
        prefs = _prefixos_item(item)
        marcado = bool(prefs) and all(p in atuais for p in prefs)
        regioes.append({**item, "marcado": marcado})
    return {"regioes": regioes, "cobertura": estrutura}


def _regiao_por_nome(db: Session, sub_base: str, nome: str) -> CoberturaRegiao | None:
    return db.scalar(
        select(CoberturaRegiao).where(
            CoberturaRegiao.sub_base == sub_base,
            CoberturaRegiao.nome == nome,
        )
    )


def marcar_regiao(db: Session, sub_base: str, codigo: str) -> dict[str, Any]:
    item = catalogo_por_codigo(codigo)
    if item is None:
        raise HTTPException(404, "Região do mapa não encontrada.")
    prefs = _prefixos_item(item)
    if not item.get("salvavel") or not prefs:
        raise HTTPException(422, "Esta região ainda não tem prefixo de CEP no ROTEVO.")
    nome = item["nome"]
    for p in prefs:
        row = db.scalar(
            select(CoberturaCepPrefixo).where(
                CoberturaCepPrefixo.sub_base == sub_base,
                CoberturaCepPrefixo.prefixo == p,
            )
        )
        if row is None or not row.ativo or not row.id_regiao:
            continue
        outra = db.get(CoberturaRegiao, int(row.id_regiao))
        nome_outra = (outra.nome if outra is not None else "").strip()
        if nome_outra and nome_outra != nome:
            raise HTTPException(
                409,
                f"O prefixo {p} já está na região {nome_outra}. Remova-o de lá antes de marcar {nome}.",
            )
    reg = _regiao_por_nome(db, sub_base, nome)
    if reg is None:
        existentes = list(
            db.scalars(select(CoberturaRegiao).where(CoberturaRegiao.sub_base == sub_base)).all()
        )
        reg = CoberturaRegiao(sub_base=sub_base, nome=nome[:120], ativo=True, ordem=len(existentes))
        db.add(reg)
        db.flush()
    else:
        reg.ativo = True
    for p in prefs:
        row = db.scalar(
            select(CoberturaCepPrefixo).where(
                CoberturaCepPrefixo.sub_base == sub_base,
                CoberturaCepPrefixo.prefixo == p,
            )
        )
        if row is None:
            db.add(CoberturaCepPrefixo(sub_base=sub_base, prefixo=p, ativo=True, id_regiao=int(reg.id)))
        else:
            row.ativo = True
            row.id_regiao = int(reg.id)
    db.flush()
    return listar_mapa(db, sub_base)


def desmarcar_regiao(
    db: Session,
    sub_base: str,
    codigo: str,
    *,
    confirmar_manuais: bool = False,
) -> dict[str, Any]:
    item = catalogo_por_codigo(codigo)
    if item is None:
        raise HTTPException(404, "Região do mapa não encontrada.")
    prefs_cat = set(_prefixos_item(item))
    nome = item["nome"]
    reg = _regiao_por_nome(db, sub_base, nome)
    manuais: list[str] = []
    rows_regiao: list[CoberturaCepPrefixo] = []
    if reg is not None:
        rows_regiao = list(
            db.scalars(
                select(CoberturaCepPrefixo).where(
                    CoberturaCepPrefixo.sub_base == sub_base,
                    CoberturaCepPrefixo.id_regiao == int(reg.id),
                )
            ).all()
        )
        manuais = [
            normalize_prefixo(row.prefixo)
            for row in rows_regiao
            if normalize_prefixo(row.prefixo) and normalize_prefixo(row.prefixo) not in prefs_cat
        ]
    if reg is not None:
        for row in rows_regiao:
            p = normalize_prefixo(row.prefixo)
            if p in prefs_cat:
                db.delete(row)
            elif p and confirmar_manuais:
                db.delete(row)
        db.flush()
        restantes = list(
            db.scalars(
                select(CoberturaCepPrefixo).where(
                    CoberturaCepPrefixo.sub_base == sub_base,
                    CoberturaCepPrefixo.id_regiao == int(reg.id),
                )
            ).all()
        )
        if not restantes:
            db.delete(reg)
    else:
        for p in prefs_cat:
            row = db.scalar(
                select(CoberturaCepPrefixo).where(
                    CoberturaCepPrefixo.sub_base == sub_base,
                    CoberturaCepPrefixo.prefixo == p,
                )
            )
            if row is not None and row.id_regiao is None:
                db.delete(row)
    db.flush()
    out = listar_mapa(db, sub_base)
    if manuais and not confirmar_manuais:
        out["prefixos_manuais_mantidos"] = sorted(set(manuais))
    return out
