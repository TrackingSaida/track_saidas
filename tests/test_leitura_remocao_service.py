"""Testes da remoção unificada de leitura."""

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from leitura_remocao_service import (
    FLUXO_COLETA,
    FLUXO_ENTRADA,
    FLUXO_SAIDA,
    avaliar_remocao_leitura,
    obter_avaliacao_por_id,
    remover_leitura_por_id,
)


def _user(**overrides):
    values = {"id": 7, "role": 2, "username": "operador", "sub_base": "SB"}
    values.update(overrides)
    return SimpleNamespace(**values)


def _saida(**overrides):
    values = {
        "id_saida": 10,
        "id_coleta": None,
        "status": "NA_BASE",
        "motoboy_id": None,
        "entregador_id": None,
        "entregador": None,
        "data": date.today(),
        "timestamp": datetime.now(),
        "username": "operador",
        "codigo": "BR123",
        "servico": "Shopee",
        "base": None,
        "sub_base": "SB",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_avaliar_entrada_dono_ok(monkeypatch):
    saida = _saida()
    db = MagicMock()
    evento = SimpleNamespace(id=1, user_id=7, status_anterior=None, evento="entrada_base")

    monkeypatch.setattr(
        "leitura_remocao_service._ultimo_evento_leitura", lambda *a, **k: evento
    )
    monkeypatch.setattr(
        "leitura_remocao_service._dono_da_leitura", lambda *a, **k: (7, "operador")
    )
    monkeypatch.setattr(
        "leitura_remocao_service._tem_eventos_posteriores", lambda *a, **k: False
    )
    monkeypatch.setattr(
        "leitura_remocao_service._pacote_criado_pela_leitura", lambda *a, **k: True
    )

    out = avaliar_remocao_leitura(db, saida=saida, current_user=_user())
    assert out["pode_remover"] is True
    assert out["fluxo"] == FLUXO_ENTRADA
    assert out["apagar"] is True


def test_avaliar_entrada_bloqueia_nao_dono():
    saida = _saida(username="outro")
    db = MagicMock()
    # _dono_da_leitura will call scalar for hist
    db.scalar.return_value = SimpleNamespace(user_id=99, status_anterior=None)
    db.get.return_value = SimpleNamespace(username="outro")

    out = avaliar_remocao_leitura(db, saida=saida, current_user=_user(id=7, role=2))
    assert out["pode_remover"] is False
    assert "admin" in (out["motivo_bloqueio"] or "").lower() or "operador" in (
        out["motivo_bloqueio"] or ""
    ).lower()


def test_avaliar_entrada_admin_terceiro(monkeypatch):
    saida = _saida()
    db = MagicMock()
    monkeypatch.setattr(
        "leitura_remocao_service._dono_da_leitura", lambda *a, **k: (99, "outro")
    )
    monkeypatch.setattr(
        "leitura_remocao_service._ultimo_evento_leitura",
        lambda *a, **k: SimpleNamespace(id=1, user_id=99, status_anterior="coletado"),
    )
    monkeypatch.setattr(
        "leitura_remocao_service._tem_eventos_posteriores", lambda *a, **k: False
    )
    monkeypatch.setattr(
        "leitura_remocao_service._pacote_criado_pela_leitura", lambda *a, **k: False
    )

    out = avaliar_remocao_leitura(
        db, saida=saida, current_user=_user(id=1, role=1, username="admin")
    )
    assert out["pode_remover"] is True
    assert out["apagar"] is False


def test_avaliar_saida_bloqueia_em_rota():
    saida = _saida(status="EM_ROTA", motoboy_id=3)
    db = MagicMock()
    out = avaliar_remocao_leitura(db, saida=saida, current_user=_user())
    assert out["pode_remover"] is False
    assert out["fluxo"] is None


def test_avaliar_saida_ok(monkeypatch):
    saida = _saida(status="SAIU_PARA_ENTREGA", motoboy_id=3, id_coleta=5)
    db = MagicMock()
    monkeypatch.setattr(
        "leitura_remocao_service._dono_da_leitura", lambda *a, **k: (7, "operador")
    )
    monkeypatch.setattr(
        "leitura_remocao_service._ultimo_evento_leitura",
        lambda *a, **k: SimpleNamespace(id=2, user_id=7, status_anterior="coletado"),
    )
    monkeypatch.setattr(
        "leitura_remocao_service._tem_eventos_posteriores", lambda *a, **k: False
    )
    monkeypatch.setattr(
        "leitura_remocao_service._pacote_criado_pela_leitura", lambda *a, **k: False
    )

    out = avaliar_remocao_leitura(db, saida=saida, current_user=_user())
    assert out["pode_remover"] is True
    assert out["fluxo"] == FLUXO_SAIDA
    assert out["status_anterior"] == "coletado"


def test_remover_por_id_bloqueado(monkeypatch):
    db = MagicMock()
    saida = _saida(status="EM_ROTA")
    results = [None, saida]

    def scalar_side_effect(*args, **kwargs):
        if results:
            return results.pop(0)
        return None

    db.scalar.side_effect = scalar_side_effect

    with pytest.raises(HTTPException) as exc:
        remover_leitura_por_id(
            db, sub_base="SB", current_user=_user(), id_saida=10
        )
    assert exc.value.status_code == 409


def test_avaliar_entrada_promoveu_coleta(monkeypatch):
    saida = _saida(id_coleta=22, status="NA_BASE")
    db = MagicMock()
    monkeypatch.setattr(
        "leitura_remocao_service._dono_da_leitura", lambda *a, **k: (7, "operador")
    )
    monkeypatch.setattr(
        "leitura_remocao_service._ultimo_evento_leitura",
        lambda *a, **k: SimpleNamespace(id=3, user_id=7, status_anterior="coletado"),
    )
    monkeypatch.setattr(
        "leitura_remocao_service._tem_eventos_posteriores", lambda *a, **k: False
    )
    monkeypatch.setattr(
        "leitura_remocao_service._pacote_criado_pela_leitura", lambda *a, **k: False
    )

    out = avaliar_remocao_leitura(db, saida=saida, current_user=_user())
    assert out["pode_remover"] is True
    assert out["fluxo"] == FLUXO_ENTRADA
    assert out["apagar"] is False
    assert out["status_anterior"] == "coletado"


def test_avaliar_saida_criou_pacote(monkeypatch):
    saida = _saida(status="SAIU_PARA_ENTREGA", motoboy_id=3, id_coleta=None)
    db = MagicMock()
    monkeypatch.setattr(
        "leitura_remocao_service._dono_da_leitura", lambda *a, **k: (7, "operador")
    )
    monkeypatch.setattr(
        "leitura_remocao_service._ultimo_evento_leitura",
        lambda *a, **k: SimpleNamespace(id=4, user_id=7, status_anterior=None),
    )
    monkeypatch.setattr(
        "leitura_remocao_service._tem_eventos_posteriores", lambda *a, **k: False
    )
    monkeypatch.setattr(
        "leitura_remocao_service._pacote_criado_pela_leitura", lambda *a, **k: True
    )

    out = avaliar_remocao_leitura(db, saida=saida, current_user=_user())
    assert out["pode_remover"] is True
    assert out["fluxo"] == FLUXO_SAIDA
    assert out["apagar"] is True
    assert out["efeito"] == "apagar_registro"


def test_avaliar_saida_sessao_confirmada_permite_correcao(monkeypatch):
    """Após finalizar/confirmar sessão, ainda pode remover enquanto status for saída."""
    saida = _saida(status="SAIU_PARA_ENTREGA", motoboy_id=3, id_coleta=1)
    db = MagicMock()
    monkeypatch.setattr(
        "leitura_remocao_service._dono_da_leitura", lambda *a, **k: (7, "operador")
    )
    monkeypatch.setattr(
        "leitura_remocao_service._ultimo_evento_leitura",
        lambda *a, **k: SimpleNamespace(id=5, user_id=7, status_anterior="NA_BASE"),
    )
    monkeypatch.setattr(
        "leitura_remocao_service._tem_eventos_posteriores", lambda *a, **k: True
    )
    # Eventos de ciclo de sessão/conferência não bloqueiam.
    db.scalars.return_value.all.return_value = [
        SimpleNamespace(evento="sessao_leitura_finalizada"),
        SimpleNamespace(evento="saida_confirmada"),
        SimpleNamespace(evento="saida_conferida"),
    ]
    monkeypatch.setattr(
        "leitura_remocao_service._pacote_criado_pela_leitura", lambda *a, **k: False
    )
    monkeypatch.setattr(
        "leitura_remocao_service._fechamento_bloqueia_remocao", lambda *a, **k: None
    )

    out = avaliar_remocao_leitura(db, saida=saida, current_user=_user())
    assert out["pode_remover"] is True
    assert out["fluxo"] == FLUXO_SAIDA


def test_avaliar_saida_evento_entregue_bloqueia(monkeypatch):
    saida = _saida(status="SAIU_PARA_ENTREGA", motoboy_id=3, id_coleta=1)
    db = MagicMock()
    monkeypatch.setattr(
        "leitura_remocao_service._dono_da_leitura", lambda *a, **k: (7, "operador")
    )
    monkeypatch.setattr(
        "leitura_remocao_service._ultimo_evento_leitura",
        lambda *a, **k: SimpleNamespace(id=5, user_id=7, status_anterior="NA_BASE"),
    )
    monkeypatch.setattr(
        "leitura_remocao_service._tem_eventos_posteriores", lambda *a, **k: True
    )
    db.scalars.return_value.all.return_value = [
        SimpleNamespace(evento="saida_confirmada"),
        SimpleNamespace(evento="entregue"),
    ]

    out = avaliar_remocao_leitura(db, saida=saida, current_user=_user())
    assert out["pode_remover"] is False
    assert "posteriores" in (out["motivo_bloqueio"] or "").lower()


def test_avaliar_coleta_delega(monkeypatch):
    saida = _saida(status="coletado", id_coleta=9, motoboy_id=None)
    db = MagicMock()

    def fake_avaliar(db_arg, *, saida, current_user, data_operacao=None):
        assert saida.id_saida == 10
        assert current_user.id == 7
        return True, None, 7

    monkeypatch.setattr(
        "coleta_leituras_service.avaliar_remocao",
        fake_avaliar,
    )

    out = avaliar_remocao_leitura(db, saida=saida, current_user=_user())
    assert out["pode_remover"] is True
    assert out["fluxo"] == FLUXO_COLETA


def test_avaliar_coleta_fechamento_pago_bloqueia(monkeypatch):
    saida = _saida(status="coletado", id_coleta=9)
    db = MagicMock()

    monkeypatch.setattr(
        "coleta_leituras_service.avaliar_remocao",
        lambda *a, **k: (
            False,
            "A coleta pertence a um período com fechamento do entregador já pago e não pode mais ser alterada.",
            7,
        ),
    )

    out = avaliar_remocao_leitura(db, saida=saida, current_user=_user())
    assert out["pode_remover"] is False
    assert "pago" in (out["motivo_bloqueio"] or "").lower()


def test_avaliar_motoboy_nao_remove_leitura_de_outro(monkeypatch):
    saida = _saida(status="SAIU_PARA_ENTREGA", motoboy_id=3)
    db = MagicMock()
    monkeypatch.setattr(
        "leitura_remocao_service._dono_da_leitura", lambda *a, **k: (55, "outro")
    )
    monkeypatch.setattr(
        "leitura_remocao_service._ultimo_evento_leitura",
        lambda *a, **k: SimpleNamespace(id=6, user_id=55, status_anterior="NA_BASE"),
    )

    out = avaliar_remocao_leitura(
        db, saida=saida, current_user=_user(id=7, role=4, username="motoboy")
    )
    assert out["pode_remover"] is False


def test_avaliar_admin_remove_leitura_de_outro(monkeypatch):
    saida = _saida(status="SAIU_PARA_ENTREGA", motoboy_id=3, id_coleta=1)
    db = MagicMock()
    monkeypatch.setattr(
        "leitura_remocao_service._dono_da_leitura", lambda *a, **k: (55, "outro")
    )
    monkeypatch.setattr(
        "leitura_remocao_service._ultimo_evento_leitura",
        lambda *a, **k: SimpleNamespace(id=7, user_id=55, status_anterior="coletado"),
    )
    monkeypatch.setattr(
        "leitura_remocao_service._tem_eventos_posteriores", lambda *a, **k: False
    )
    monkeypatch.setattr(
        "leitura_remocao_service._pacote_criado_pela_leitura", lambda *a, **k: False
    )

    out = avaliar_remocao_leitura(
        db, saida=saida, current_user=_user(id=1, role=0, username="root")
    )
    assert out["pode_remover"] is True
    assert out["fluxo"] == FLUXO_SAIDA


def test_obter_avaliacao_outra_sub_base_bloqueia():
    db = MagicMock()
    db.scalar.return_value = None

    with pytest.raises(HTTPException) as exc:
        obter_avaliacao_por_id(
            db, sub_base="SB", current_user=_user(), id_saida=999
        )
    assert exc.value.status_code == 404


def test_avaliar_fluxo_esperado_bloqueia_outra_etapa(monkeypatch):
    saida = _saida(status="NA_BASE")
    db = MagicMock()
    monkeypatch.setattr(
        "leitura_remocao_service._dono_da_leitura", lambda *a, **k: (7, "operador")
    )
    monkeypatch.setattr(
        "leitura_remocao_service._ultimo_evento_leitura",
        lambda *a, **k: SimpleNamespace(id=8, user_id=7, status_anterior=None),
    )
    monkeypatch.setattr(
        "leitura_remocao_service._tem_eventos_posteriores", lambda *a, **k: False
    )
    monkeypatch.setattr(
        "leitura_remocao_service._pacote_criado_pela_leitura", lambda *a, **k: True
    )

    out = avaliar_remocao_leitura(
        db, saida=saida, current_user=_user(), fluxo_esperado=FLUXO_SAIDA
    )
    assert out["pode_remover"] is False
    assert out["fluxo"] == FLUXO_ENTRADA


def _stub_deps_remocao(monkeypatch):
    import sys
    import types

    active = types.ModuleType("active_route_sync")
    active.encerrar_item_da_operacao_anterior = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "active_route_sync", active)

    sessao = types.ModuleType("saida_sessao_service")
    sessao.invalidar_vinculo_operacional = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "saida_sessao_service", sessao)

    listar = types.ModuleType("saidas_listar_service")
    listar.invalidate_listar_cache = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "saidas_listar_service", listar)


def test_remover_saida_desatribuir_grava_historico_leitura_removida(monkeypatch):
    saida = _saida(status="SAIU_PARA_ENTREGA", motoboy_id=3, id_coleta=5, codigo="BR1")
    db = MagicMock()
    db.scalar.side_effect = [None, saida]
    _stub_deps_remocao(monkeypatch)

    monkeypatch.setattr(
        "leitura_remocao_service.avaliar_remocao_leitura",
        lambda *a, **k: {
            "pode_remover": True,
            "fluxo": FLUXO_SAIDA,
            "apagar": False,
            "status_anterior": "coletado",
            "efeito": "desatribuir_reverter_para_coletado",
        },
    )
    monkeypatch.setattr(
        "leitura_remocao_service._dono_da_leitura", lambda *a, **k: (7, "operador")
    )

    out = remover_leitura_por_id(
        db, sub_base="SB", current_user=_user(), id_saida=10
    )
    assert out["removido"] is True
    assert out["efeito"] == "desatribuir_reverter_para_coletado"
    assert saida.status == "coletado"
    assert saida.motoboy_id is None

    hist = next(
        (c.args[0] for c in db.add.call_args_list if getattr(c.args[0], "evento", None) == "leitura_removida"),
        None,
    )
    assert hist is not None
    assert hist.status_novo == "coletado"
    assert '"fluxo": "saida"' in (hist.payload or "")


def test_remover_entrada_apagar_grava_historico_antes_de_apagar(monkeypatch):
    saida = _saida(status="NA_BASE", codigo="BR2")
    db = MagicMock()
    db.scalar.side_effect = [None, saida]
    _stub_deps_remocao(monkeypatch)

    monkeypatch.setattr(
        "leitura_remocao_service.avaliar_remocao_leitura",
        lambda *a, **k: {
            "pode_remover": True,
            "fluxo": FLUXO_ENTRADA,
            "apagar": True,
            "status_anterior": None,
            "efeito": "apagar_registro",
        },
    )
    monkeypatch.setattr(
        "leitura_remocao_service._dono_da_leitura", lambda *a, **k: (7, "operador")
    )
    monkeypatch.setattr(
        "leitura_remocao_service._apagar_saida", lambda *a, **k: None
    )

    out = remover_leitura_por_id(
        db, sub_base="SB", current_user=_user(), id_saida=10
    )
    assert out["removido"] is True
    assert out["efeito"] == "apagar_registro"

    eventos = [
        c.args[0]
        for c in db.add.call_args_list
        if getattr(c.args[0], "evento", None) == "leitura_removida"
    ]
    assert len(eventos) == 1
    assert '"fluxo": "entrada"' in (eventos[0].payload or "")
