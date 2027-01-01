from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from coleta_agenda_pure import dia_permite_lancamento_coleta
from models import (
    BasePreco,
    Coleta,
    ColetaCalendarioExcecao,
    ColetaExecucao,
    ColetaExecucaoParticipante,
    Motoboy,
    Owner,
    User,
)

MODOS_COM_COLETA = {"codigo", "coleta_manual", "ambos"}
MODOS_PARTICIPANTES = {"n", "um"}


def participantes_modo_owner(owner: Owner) -> str:
    """n = vários sem restrição; um = um por vez (exige Ajudar). Default n."""
    modo = (getattr(owner, "coleta_participantes_modo", None) or "n").strip().lower()
    return modo if modo in MODOS_PARTICIPANTES else "n"


def exige_confirmacao_ajudar(
    *,
    modo: str,
    ja_participa: bool,
    outros_ativos: list,
    ajudar: bool,
    retroativo: bool,
) -> bool:
    """True quando o iniciar deve responder 409 com pode_ajudar."""
    if modo != "um":
        return False
    if ja_participa or not outros_ativos or ajudar or retroativo:
        return False
    return True


def deve_reabrir_participacao_finalizada(*, status_execucao: Optional[str], retroativo: bool) -> bool:
    """Reabre a própria participação se a base ainda está Em coleta, ou no retroativo admin."""
    if retroativo:
        return True
    return (status_execucao or "").strip() == "em_coleta"


def quantidade_manual_deve_somar(
    *,
    status_participante: Optional[str],
    quantidade_atual: int,
    acrescentar: bool,
) -> bool:
    """Sessão reaberta com volume já lançado soma o delta; não substitui o total."""
    if acrescentar:
        return True
    if (status_participante or "").strip() != "em_coleta":
        return False
    return int(quantidade_atual or 0) > 0


def status_participante_apos_leitura(
    *,
    status_execucao: Optional[str],
    status_participante: Optional[str],
) -> str:
    """
    Sessão aberta por iniciar permanece Em coleta até Finalizar.
    Lote/importação sem sessão (web) e acréscimo em base já fechada continuam finalizado.
    """
    if (status_execucao or "").strip() in ("coletado", "sem_volume"):
        return "finalizado"
    if (status_participante or "").strip() == "em_coleta":
        return "em_coleta"
    return "finalizado"


def combinar_modo_execucao(atual: str, solicitado: str) -> str:
    """Mantém o modo real usado na execução sem impedir colaboração no modo ambos."""
    if atual == solicitado:
        return atual
    if atual == "ambos" or solicitado == "ambos":
        return "ambos"
    if {atual, solicitado} == {"codigo", "coleta_manual"}:
        return "ambos"
    return solicitado


def _quantidade_participante(item: ColetaExecucaoParticipante) -> int:
    return int(item.shopee or 0) + int(item.mercado_livre or 0) + int(item.avulso or 0)


def execucao_tem_quantidade(execucao: ColetaExecucao) -> bool:
    """True se algum participante da execução já tem pacote lançado."""
    return any(_quantidade_participante(item) > 0 for item in (execucao.participantes or []))


def base_dia_tem_leitura(
    db: Session,
    *,
    sub_base: str,
    base_nome: str,
    data_operacao: date,
) -> bool:
    """True se já existe pacote (Saída) coletado na base no dia operacional."""
    from models import Saida

    nome = (base_nome or "").strip()
    if not nome:
        return False
    existe = db.scalar(
        select(Saida.id_saida)
        .where(
            Saida.sub_base == sub_base,
            func.upper(Saida.base) == nome.upper(),
            Saida.data == data_operacao,
        )
        .limit(1)
    )
    return existe is not None


def exigir_pode_marcar_sem_volume(
    db: Session,
    *,
    execucao: ColetaExecucao,
    base_nome: str,
    sub_base: str,
    data_operacao: date,
) -> None:
    """
    Sem volume só em base/dia sem pacote.
    Recusa se já houver quantidade em participante ou leitura (Saída).
    """
    if execucao_tem_quantidade(execucao) or base_dia_tem_leitura(
        db,
        sub_base=sub_base,
        base_nome=base_nome,
        data_operacao=data_operacao,
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "VOLUME_EXISTENTE",
                "message": "Esta base já possui pacotes coletados neste dia. Não é possível marcar sem volume.",
            },
        )


def atualizar_status_execucao(execucao: ColetaExecucao) -> None:
    participantes = list(execucao.participantes or [])
    if any(getattr(item, "status", "finalizado") == "em_coleta" for item in participantes):
        execucao.status = "em_coleta"
    elif not participantes:
        # Sem participantes a execução deve ser removida pelo caller; não marca coletado.
        execucao.atualizado_em = datetime.now()
        return
    elif any(_quantidade_participante(item) > 0 for item in participantes):
        # Volume prevalece sobre flag sem_volume de outro participante.
        execucao.status = "coletado"
    elif all(bool(item.sem_volume) for item in participantes):
        execucao.status = "sem_volume"
    else:
        execucao.status = "coletado"
    execucao.atualizado_em = datetime.now()


def _participacao_aberta_hoje(participante: ColetaExecucaoParticipante, hoje: date) -> bool:
    """Lançamento retroativo feito hoje continua Em coleta até finalizar."""
    if getattr(participante, "status", "finalizado") != "em_coleta":
        return False
    momento = getattr(participante, "atualizado_em", None)
    return bool(momento) and momento.date() == hoje


def _recarregar_participantes(db: Session, execucao: ColetaExecucao) -> list[ColetaExecucaoParticipante]:
    db.flush()
    db.expire(execucao, ["participantes"])
    return list(execucao.participantes or [])


def _encerrar_execucao_dia_anterior(db: Session, execucao: ColetaExecucao, hoje: date) -> str:
    """
    Dia passado não fica Em coleta.

    Com volume → finaliza e a execução vira coletado.
    Sem volume marcado → finaliza e a execução vira sem_volume.
    Aberta sem lançamento → remove a participação; sem ninguém, apaga a execução.
    Participação alterada hoje permanece aberta.

    Retorna removida, alterada ou igual.
    """
    participantes = list(execucao.participantes or [])
    if any(_participacao_aberta_hoje(item, hoje) for item in participantes):
        return "igual"

    alterou = False
    for participante in participantes:
        if getattr(participante, "status", "finalizado") != "em_coleta":
            continue
        if participante_sem_lancamento(participante):
            db.delete(participante)
        else:
            participante.status = "finalizado"
            participante.versao = int(participante.versao or 1) + 1
            participante.atualizado_em = datetime.now()
        alterou = True

    if not alterou and execucao.status != "em_coleta":
        return "igual"

    vivos = _recarregar_participantes(db, execucao) if alterou else participantes
    if not vivos:
        db.delete(execucao)
        db.flush()
        return "removida"

    antes = execucao.status
    atualizar_status_execucao(execucao)
    if alterou or execucao.status != antes:
        return "alterada"
    return "igual"


def encerrar_coletas_dias_anteriores(
    db: Session,
    execucoes: list[ColetaExecucao],
    *,
    hoje: Optional[date] = None,
) -> list[ColetaExecucao]:
    """Grava o status de dias anteriores que ficaram Em coleta. O dia de hoje não muda."""
    if hoje is None:
        from coleta_a_coletar_service import hoje_operacao

        hoje = hoje_operacao()
    alterou = False
    restantes: list[ColetaExecucao] = []
    for execucao in list(execucoes or []):
        if execucao.data_operacao >= hoje:
            restantes.append(execucao)
            continue
        resultado = _encerrar_execucao_dia_anterior(db, execucao, hoje)
        if resultado == "removida":
            alterou = True
            continue
        if resultado == "alterada":
            alterou = True
        restantes.append(execucao)
    if alterou:
        db.commit()
    return restantes


def participante_sem_lancamento(participante: ColetaExecucaoParticipante) -> bool:
    """True quando o usuário só selecionou a base, sem volume/leitura/sem_volume."""
    return _quantidade_participante(participante) == 0 and not bool(participante.sem_volume)


def liberar_participacao_vazia(
    db: Session,
    *,
    execucao: ColetaExecucao,
    participante: ColetaExecucaoParticipante,
) -> bool:
    """
    Remove participação sem lançamento. Se ninguém restar, apaga a execução
    (base volta a Pendente). Retorna True se removeu.
    """
    if not participante_sem_lancamento(participante):
        return False
    db.delete(participante)
    db.flush()
    restantes = [
        item
        for item in (execucao.participantes or [])
        if item.id_participante != participante.id_participante
    ]
    if not restantes:
        db.delete(execucao)
    else:
        atualizar_status_execucao(execucao)
    return True


def liberar_participacoes_vazias_do_usuario(
    db: Session,
    *,
    sub_base: str,
    user_id: int,
    data_operacao: date,
    exceto_base_id: Optional[int] = None,
) -> int:
    """
    Ao trocar de base sem informar volume, libera as outras participações
    'em_coleta' vazias do mesmo usuário no dia.
    """
    stmt = (
        select(ColetaExecucaoParticipante)
        .join(ColetaExecucao, ColetaExecucaoParticipante.execucao_id == ColetaExecucao.id_execucao)
        .where(
            ColetaExecucaoParticipante.sub_base == sub_base,
            ColetaExecucaoParticipante.user_id == user_id,
            ColetaExecucaoParticipante.status == "em_coleta",
            ColetaExecucao.data_operacao == data_operacao,
        )
    )
    if exceto_base_id is not None:
        stmt = stmt.where(ColetaExecucao.base_id != exceto_base_id)
    liberados = 0
    for participante in list(db.scalars(stmt).all()):
        execucao = participante.execucao
        if not execucao:
            continue
        if liberar_participacao_vazia(db, execucao=execucao, participante=participante):
            liberados += 1
    return liberados


def obter_owner(db: Session, sub_base: str) -> Owner:
    owner = db.scalar(select(Owner).where(Owner.sub_base == sub_base))
    if not owner:
        raise HTTPException(403, "Owner não encontrado para esta sub_base.")
    return owner


def modo_coleta(db: Session, sub_base: str) -> str:
    owner = obter_owner(db, sub_base)
    if bool(owner.ignorar_coleta):
        return "desativado"
    modo = (owner.modo_operacao or "codigo").strip().lower()
    return modo if modo in MODOS_COM_COLETA else "codigo"


def exigir_modo(db: Session, sub_base: str, esperado: str) -> None:
    atual = modo_coleta(db, sub_base)
    permitido = atual == esperado or atual == "ambos"
    if not permitido:
        rotulo = "manual" if esperado == "coleta_manual" else "por leitura"
        raise HTTPException(
            403,
            f"Coleta {rotulo} indisponível. O owner está configurado no modo '{atual}'.",
        )


def exigir_coleta_ativa(db: Session, sub_base: str) -> str:
    """Garante que a coleta do owner não está desativada; retorna o modo atual."""
    atual = modo_coleta(db, sub_base)
    if atual == "desativado":
        raise HTTPException(403, "Coleta indisponível. O owner está com a coleta desativada.")
    return atual


def nome_operacional_base(base: BasePreco) -> str:
    nome = ((getattr(base, "base", None) or "")).strip()
    if nome:
        return nome
    id_base = getattr(base, "id_base", None)
    return f"Seller {int(id_base)}" if id_base is not None else "Seller"


def buscar_base_por_nome_ou_id(db: Session, sub_base: str, nome: str) -> Optional[BasePreco]:
    bruto = (nome or "").strip()
    if not bruto:
        return None
    row = db.scalar(
        select(BasePreco).where(
            BasePreco.sub_base == sub_base,
            func.upper(BasePreco.base) == bruto.upper(),
        )
    )
    if row is not None:
        return row
    if bruto.startswith("#"):
        try:
            id_base = int(bruto[1:])
        except ValueError:
            id_base = None
        if id_base:
            return db.scalar(
                select(BasePreco).where(BasePreco.sub_base == sub_base, BasePreco.id_base == id_base)
            )
    return None


def resolver_base(db: Session, sub_base: str, *, base_id: Optional[int] = None, nome: Optional[str] = None) -> BasePreco:
    if base_id is not None:
        base = db.scalar(
            select(BasePreco).where(BasePreco.sub_base == sub_base, BasePreco.id_base == base_id)
        )
    elif nome:
        base = buscar_base_por_nome_ou_id(db, sub_base, nome)
    else:
        raise HTTPException(422, "Informe a base da coleta.")
    if not base:
        raise HTTPException(404, "Base não encontrada nesta sub_base.")
    if not bool(base.ativo):
        raise HTTPException(409, "A base está inativa.")
    return base


def resolver_executor(db: Session, current_user: User, executor_user_id: Optional[int] = None) -> tuple[User, Optional[int]]:
    role_raw = getattr(current_user, "role", -1)
    role = int(role_raw) if role_raw is not None else -1
    if executor_user_id is not None and executor_user_id != current_user.id:
        if role not in (0, 1, 2):
            raise HTTPException(403, "Somente admin/root pode lançar para outro usuário.")
        executor = db.get(User, executor_user_id)
    else:
        executor = db.get(User, current_user.id)
    if not executor or not executor.status:
        raise HTTPException(404, "Executor não encontrado nesta sub_base.")
    # Root/admin: sub_base do JWT (selecionada no login) pode diferir de users.sub_base.
    claim_sub = (getattr(current_user, "sub_base", None) or "").strip()
    exec_sub = (getattr(executor, "sub_base", None) or "").strip()
    if role not in (0, 1) and exec_sub != claim_sub:
        raise HTTPException(404, "Executor não encontrado nesta sub_base.")
    try:
        executor_role = int(getattr(executor, "role", -1))
    except (TypeError, ValueError):
        executor_role = -1
    # A flag de coleta é do perfil motoboy. Staff logado não herda ficha antiga.
    if executor_role != 4:
        return executor, None
    motoboy = db.scalar(select(Motoboy).where(Motoboy.user_id == executor.id))
    if motoboy and not bool(getattr(motoboy, "pode_realizar_coleta", False)):
        raise HTTPException(403, "Este motoboy não possui permissão para realizar coletas.")
    return executor, int(motoboy.id_motoboy) if motoboy else None


def _tipo_excecao_calendario_dia(
    db: Session,
    *,
    sub_base: str,
    base_id: Optional[int],
    data_operacao: date,
) -> Optional[str]:
    """Exceção da base no dia prevalece sobre a global."""
    excecoes = list(
        db.scalars(
            select(ColetaCalendarioExcecao).where(
                ColetaCalendarioExcecao.sub_base == sub_base,
                ColetaCalendarioExcecao.data == data_operacao,
            )
        ).all()
    )
    if not excecoes:
        return None
    if base_id is not None:
        for item in excecoes:
            if item.base_id is not None and int(item.base_id) == int(base_id):
                return (item.tipo or "").strip() or None
    for item in excecoes:
        if item.base_id is None:
            return (item.tipo or "").strip() or None
    return None


def exigir_dia_programado(
    db: Session,
    *,
    sub_base: str,
    base: BasePreco,
    data_operacao: date,
) -> None:
    """Bloqueia lançamento fora da agenda confirmada (salvo Coleta extra)."""
    tipo = _tipo_excecao_calendario_dia(
        db,
        sub_base=sub_base,
        base_id=getattr(base, "id_base", None),
        data_operacao=data_operacao,
    )
    ok, msg = dia_permite_lancamento_coleta(
        agenda_confirmada=bool(getattr(base, "agenda_coleta_confirmada", False)),
        dias_coleta=getattr(base, "dias_coleta", None),
        weekday=data_operacao.isoweekday(),
        tipo_excecao=tipo,
    )
    if not ok:
        raise HTTPException(422, msg or "Dia fora da agenda de coleta da base.")


def obter_ou_criar_execucao(
    db: Session,
    *,
    sub_base: str,
    base: BasePreco,
    data_operacao: date,
    modo: str,
) -> ColetaExecucao:
    exigir_dia_programado(
        db,
        sub_base=sub_base,
        base=base,
        data_operacao=data_operacao,
    )
    execucao = db.scalar(
        select(ColetaExecucao).where(
            ColetaExecucao.sub_base == sub_base,
            ColetaExecucao.base_id == base.id_base,
            ColetaExecucao.data_operacao == data_operacao,
        )
    )
    if execucao:
        if execucao.modo != modo:
            execucao.modo = combinar_modo_execucao(execucao.modo, modo)
        return execucao
    execucao = ColetaExecucao(
        sub_base=sub_base,
        base_id=base.id_base,
        data_operacao=data_operacao,
        modo=modo,
        status="em_coleta",
    )
    db.add(execucao)
    db.flush()
    return execucao


def agregar_leitura(
    db: Session,
    *,
    current_user: User,
    coleta: Coleta,
    base_nome: str,
    data_operacao: Optional[date] = None,
) -> ColetaExecucaoParticipante:
    sub_base = current_user.sub_base
    exigir_modo(db, sub_base, "codigo")
    base = resolver_base(db, sub_base, nome=base_nome)
    executor, motoboy_id = resolver_executor(db, current_user)
    dia = data_operacao or date.today()
    execucao = obter_ou_criar_execucao(
        db,
        sub_base=sub_base,
        base=base,
        data_operacao=dia,
        modo="codigo",
    )
    # Se a execução ainda está pendente de início, marca Em coleta para os demais verem.
    if execucao.status not in ("coletado", "sem_volume", "em_coleta"):
        execucao.status = "em_coleta"
    participante = db.scalar(
        select(ColetaExecucaoParticipante).where(
            ColetaExecucaoParticipante.execucao_id == execucao.id_execucao,
            ColetaExecucaoParticipante.user_id == executor.id,
        )
    )
    if not participante:
        participante = ColetaExecucaoParticipante(
            execucao_id=execucao.id_execucao,
            sub_base=sub_base,
            user_id=executor.id,
            motoboy_id=motoboy_id,
            username=executor.username,
            shopee=int(coleta.shopee or 0),
            mercado_livre=int(coleta.mercado_livre or 0),
            avulso=int(coleta.avulso or 0),
            pacotes_g=int(coleta.pacotes_g or 0),
            status=status_participante_apos_leitura(
                status_execucao=getattr(execucao, "status", None),
                status_participante=None,
            ),
            atualizado_por_user_id=current_user.id,
        )
        db.add(participante)
        db.flush()
    else:
        participante.shopee += int(coleta.shopee or 0)
        participante.mercado_livre += int(coleta.mercado_livre or 0)
        participante.avulso += int(coleta.avulso or 0)
        participante.pacotes_g += int(coleta.pacotes_g or 0)
        participante.status = status_participante_apos_leitura(
            status_execucao=getattr(execucao, "status", None),
            status_participante=getattr(participante, "status", None),
        )
    participante.sem_volume = False
    participante.versao += 1
    participante.atualizado_em = datetime.now()
    participante.atualizado_por_user_id = current_user.id
    # Evita coleção stale: participante novo precisa entrar no cálculo do status.
    _recarregar_participantes(db, execucao)
    atualizar_status_execucao(execucao)
    coleta.execucao_id = execucao.id_execucao
    coleta.participante_id = participante.id_participante
    return participante
