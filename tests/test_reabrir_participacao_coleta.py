"""Reabrir participação quando a base ainda está Em coleta."""
import os

os.environ.setdefault("DATABASE_URL", "postgresql://pytest:pytest@localhost/pytest")
os.environ.setdefault("SECRET_KEY", "test-secret")

from coleta_operacional_service import (
    deve_reabrir_participacao_finalizada,
    exige_confirmacao_ajudar,
    quantidade_manual_deve_somar,
    status_participante_apos_leitura,
)


def test_reabre_quando_base_ainda_em_coleta():
    assert deve_reabrir_participacao_finalizada(status_execucao="em_coleta", retroativo=False) is True


def test_nao_reabre_quando_base_ja_coletada():
    assert deve_reabrir_participacao_finalizada(status_execucao="coletado", retroativo=False) is False
    assert deve_reabrir_participacao_finalizada(status_execucao="sem_volume", retroativo=False) is False


def test_retroativo_continua_reabrindo():
    assert deve_reabrir_participacao_finalizada(status_execucao="coletado", retroativo=True) is True


def test_leitura_mantem_sessao_aberta_ate_finalizar():
    assert (
        status_participante_apos_leitura(
            status_execucao="em_coleta",
            status_participante="em_coleta",
        )
        == "em_coleta"
    )


def test_lote_sem_sessao_continua_finalizando():
    assert (
        status_participante_apos_leitura(
            status_execucao="em_coleta",
            status_participante=None,
        )
        == "finalizado"
    )
    assert (
        status_participante_apos_leitura(
            status_execucao="em_coleta",
            status_participante="finalizado",
        )
        == "finalizado"
    )


def test_acrescimo_em_base_coletada_nao_reabre_participacao():
    assert (
        status_participante_apos_leitura(
            status_execucao="coletado",
            status_participante="em_coleta",
        )
        == "finalizado"
    )
    assert (
        status_participante_apos_leitura(
            status_execucao="sem_volume",
            status_participante="finalizado",
        )
        == "finalizado"
    )


def test_um_por_vez_quem_ja_participou_nao_exige_ajudar():
    assert (
        exige_confirmacao_ajudar(
            modo="um",
            ja_participa=True,
            outros_ativos=["fernando.vieira"],
            ajudar=False,
            retroativo=False,
        )
        is False
    )


def test_quantidade_manual_soma_quando_sessao_reaberta_ja_tem_volume():
    assert (
        quantidade_manual_deve_somar(
            status_participante="em_coleta",
            quantidade_atual=4,
            acrescentar=False,
        )
        is True
    )
    assert (
        quantidade_manual_deve_somar(
            status_participante="em_coleta",
            quantidade_atual=0,
            acrescentar=False,
        )
        is False
    )
    assert (
        quantidade_manual_deve_somar(
            status_participante="finalizado",
            quantidade_atual=4,
            acrescentar=True,
        )
        is True
    )
    assert (
        quantidade_manual_deve_somar(
            status_participante="finalizado",
            quantidade_atual=4,
            acrescentar=False,
        )
        is False
    )


def test_acrescimo_na_sessao_reaberta_mantem_participacao_aberta():
    assert (
        status_participante_apos_leitura(
            status_execucao="em_coleta",
            status_participante="em_coleta",
        )
        == "em_coleta"
    )
    assert (
        status_participante_apos_leitura(
            status_execucao="coletado",
            status_participante="finalizado",
        )
        == "finalizado"
    )


def test_varios_nao_bloqueia_entrada_com_outro_coletor():
    assert (
        exige_confirmacao_ajudar(
            modo="n",
            ja_participa=False,
            outros_ativos=["fernando.vieira"],
            ajudar=False,
            retroativo=False,
        )
        is False
    )
