"""Felicitação de parceria e alertas de antecedência para o root."""
from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import date
from typing import Iterable, Optional

from aniversario_greeting import ASSINATURA, hoje_sao_paulo

MARCOS_ALERTA_ROOT = (30, 20, 15, 10, 5)
ROLES_FELICITACAO = (1, 2, 3)


@dataclass(frozen=True)
class ParceriaGreeting:
    titulo: str
    mensagem: str
    botao: str


@dataclass(frozen=True)
class ParceriaAlertaItem:
    id_owner: int
    nome: str
    data: date
    dias_restantes: int
    anos: int


@dataclass(frozen=True)
class ParceriaAlertas:
    titulo: str
    itens: tuple[ParceriaAlertaItem, ...]
    botao: str


def _dia_celebrado(criado_em: date, year: int) -> date:
    """Mês/dia da criação no ano informado. 29/02 em ano não bissexto cai em 28/02."""
    month = criado_em.month
    day = criado_em.day
    if month == 2 and day == 29:
        day = min(29, monthrange(year, 2)[1])
    return date(year, month, day)


def proximo_marco_parceria(
    criado_em: Optional[date],
    hoje: Optional[date] = None,
) -> Optional[tuple[date, int]]:
    """
    Próximo aniversário com pelo menos 1 ano.
    Se hoje for o próprio aniversário, devolve hoje.
    """
    if criado_em is None:
        return None
    ref = hoje if hoje is not None else hoje_sao_paulo()
    year = max(ref.year, criado_em.year + 1)
    cand = _dia_celebrado(criado_em, year)
    if cand < ref:
        year += 1
        cand = _dia_celebrado(criado_em, year)
    anos = cand.year - criado_em.year
    if anos < 1:
        return None
    return cand, anos


def nome_operacao(
    nome_fantasia: Optional[str] = None,
    sub_base: Optional[str] = None,
    username: Optional[str] = None,
) -> str:
    for value in (nome_fantasia, sub_base, username):
        text = (value or "").strip()
        if text:
            return text
    return "sua operação"


def _anos_label(anos: int) -> str:
    return "1 ano" if anos == 1 else f"{anos} anos"


def build_parceria_greeting(
    anos: int,
    role: Optional[int],
    nome: Optional[str] = None,
) -> ParceriaGreeting:
    operacao = nome_operacao(nome)
    tempo = _anos_label(anos)
    titulo = f"{tempo} de parceria com o Rotevo!"
    mensagem = (
        f"Hoje a {operacao} completa {tempo} de parceria com o Rotevo. "
        "Obrigado por caminhar com a gente. Que este novo ciclo traga ainda mais "
        "organização, segurança e bons resultados para a operação!\n\n"
        f"{ASSINATURA}"
    )
    try:
        role_int = int(role) if role is not None else 2
    except (TypeError, ValueError):
        role_int = 2
    botao = "Acessar meu painel" if role_int == 1 else "Começar meu dia"
    return ParceriaGreeting(titulo=titulo, mensagem=mensagem, botao=botao)


def resolve_parceria_payload(
    criado_em: Optional[date],
    role: Optional[int],
    *,
    ativo: bool = True,
    teste: bool = False,
    nome_fantasia: Optional[str] = None,
    sub_base: Optional[str] = None,
    username: Optional[str] = None,
    hoje: Optional[date] = None,
) -> Optional[ParceriaGreeting]:
    """Felicitação do dia para roles 1–3. Sem payload fora dessa regra."""
    try:
        role_int = int(role) if role is not None else None
    except (TypeError, ValueError):
        return None
    if role_int not in ROLES_FELICITACAO:
        return None
    if not ativo or teste or criado_em is None:
        return None
    ref = hoje if hoje is not None else hoje_sao_paulo()
    marco = proximo_marco_parceria(criado_em, hoje=ref)
    if marco is None:
        return None
    data_marco, anos = marco
    if data_marco != ref or anos < 1:
        return None
    return build_parceria_greeting(
        anos,
        role_int,
        nome=nome_operacao(nome_fantasia, sub_base, username),
    )


def _owner_alerta_item(owner: object, hoje: date) -> Optional[ParceriaAlertaItem]:
    if not bool(getattr(owner, "ativo", False)):
        return None
    if bool(getattr(owner, "teste", False)):
        return None
    criado_em = getattr(owner, "criado_em", None)
    if criado_em is None:
        return None
    marco = proximo_marco_parceria(criado_em, hoje=hoje)
    if marco is None:
        return None
    data_marco, anos = marco
    dias = (data_marco - hoje).days
    if dias not in MARCOS_ALERTA_ROOT:
        return None
    id_owner = getattr(owner, "id_owner", None)
    if id_owner is None:
        return None
    return ParceriaAlertaItem(
        id_owner=int(id_owner),
        nome=nome_operacao(
            getattr(owner, "nome_fantasia", None),
            getattr(owner, "sub_base", None),
            getattr(owner, "username", None),
        ),
        data=data_marco,
        dias_restantes=dias,
        anos=anos,
    )


def resolve_parceria_alertas_root(
    owners: Optional[Iterable[object]],
    role: Optional[int],
    hoje: Optional[date] = None,
) -> Optional[ParceriaAlertas]:
    """Um alerta com todos os owners do dia. Só role 0."""
    try:
        role_int = int(role) if role is not None else None
    except (TypeError, ValueError):
        return None
    if role_int != 0:
        return None
    ref = hoje if hoje is not None else hoje_sao_paulo()
    itens: list[ParceriaAlertaItem] = []
    for owner in owners or ():
        item = _owner_alerta_item(owner, ref)
        if item is not None:
            itens.append(item)
    if not itens:
        return None
    itens.sort(key=lambda item: (item.dias_restantes, item.nome.lower(), item.id_owner))
    return ParceriaAlertas(
        titulo="Aniversários de parceria se aproximando",
        itens=tuple(itens),
        botao="Entendi",
    )
