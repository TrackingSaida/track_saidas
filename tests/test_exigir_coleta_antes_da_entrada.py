"""Controle coleta antes da entrada: gate, saída e persistência da chave."""
from __future__ import annotations

from types import SimpleNamespace

from entrada_coleta_gate import (
    controle_coleta_antes_da_entrada,
    exigir_coleta_persistido,
    rejeitar_entrada_sem_coleta,
)
from saida_prerequisito import avaliar_prerequisito_saida


def test_controle_exige_as_tres_chaves():
    owner = SimpleNamespace(
        ignorar_coleta=False,
        entrada_obrigatoria_habilitada=True,
        exigir_coleta_antes_da_entrada=True,
    )
    assert controle_coleta_antes_da_entrada(owner) is True
    owner.ignorar_coleta = True
    assert controle_coleta_antes_da_entrada(owner) is False
    owner.ignorar_coleta = False
    owner.entrada_obrigatoria_habilitada = False
    assert controle_coleta_antes_da_entrada(owner) is False


def test_persistir_desliga_sem_coleta_ou_entrada():
    assert (
        exigir_coleta_persistido(
            coleta_habilitada=True,
            entrada_habilitada=True,
            solicitado=True,
        )
        is True
    )
    assert (
        exigir_coleta_persistido(
            coleta_habilitada=False,
            entrada_habilitada=True,
            solicitado=True,
        )
        is False
    )
    assert (
        exigir_coleta_persistido(
            coleta_habilitada=True,
            entrada_habilitada=False,
            solicitado=True,
        )
        is False
    )


def test_entrada_sem_controle_nao_recusa():
    assert (
        rejeitar_entrada_sem_coleta(controle_ativo=False, existe=False) is None
    )


def test_entrada_recusa_inexistente_etiqueta_e_aguardando():
    for existe, status in (
        (False, None),
        (True, "ETIQUETADO"),
        (True, "aguardando_coleta"),
    ):
        err = rejeitar_entrada_sem_coleta(
            controle_ativo=True,
            existe=existe,
            status_norm=status,
        )
        assert err and err["code"] == "NAO_COLETADO"


def test_entrada_libera_coletado_e_na_base():
    assert (
        rejeitar_entrada_sem_coleta(
            controle_ativo=True, existe=True, status_norm="coletado"
        )
        is None
    )
    assert (
        rejeitar_entrada_sem_coleta(
            controle_ativo=True, existe=True, status_norm="NA_BASE"
        )
        is None
    )


def test_entrada_outro_status_fica_com_a_regra_atual():
    assert (
        rejeitar_entrada_sem_coleta(
            controle_ativo=True, existe=True, status_norm="saiu"
        )
        is None
    )


def test_saida_coletado_exige_entrada_quando_cadeia():
    err = avaliar_prerequisito_saida(
        coleta_habilitada=True,
        entrada_habilitada=True,
        saida_existe=True,
        status_norm="coletado",
        exigir_coleta_antes_da_entrada=True,
    )
    assert err and err["code"] == "ENTRADA_OBRIGATORIA"


def test_saida_na_base_segue_com_cadeia():
    assert (
        avaliar_prerequisito_saida(
            coleta_habilitada=True,
            entrada_habilitada=True,
            saida_existe=True,
            status_norm="NA_BASE",
            exigir_coleta_antes_da_entrada=True,
        )
        is None
    )


def test_saida_inexistente_pede_coleta_e_entrada():
    err = avaliar_prerequisito_saida(
        coleta_habilitada=True,
        entrada_habilitada=True,
        saida_existe=False,
        exigir_coleta_antes_da_entrada=True,
    )
    assert err and err["code"] == "PRE_REQUISITO_SAIDA"
    assert "depois a entrada" in err["message"]


def test_saida_ou_permanece_sem_a_chave():
    assert (
        avaliar_prerequisito_saida(
            coleta_habilitada=True,
            entrada_habilitada=True,
            saida_existe=True,
            status_norm="coletado",
            exigir_coleta_antes_da_entrada=False,
        )
        is None
    )

