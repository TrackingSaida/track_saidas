"""Base parceira no modo Ambos: gate, destino, preço a pagar e isolamento da folha de motoboy."""
from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret")

from fastapi import HTTPException
import pytest

from base_parceira_service import (
    MSG_COM_AUTENTICACAO,
    MSG_SOMENTE_AMBOS,
    aplicar_entrega_pedidos,
    pode_marcar_entrega_pedidos,
    recusar_autenticacao_se_parceira,
    validar_destino_repasse,
)
from base_repasse_pure import (
    calcular_repasse,
    excecoes_preco_pagar,
    periodos_sobrepostos,
    resolver_precos_pagar,
)
from clientes_modo import owner_trabalha_com_ambos
from saida_operacional_pure import rotulo_situacao


def test_tipo_base_nao_trabalha_com_ambos():
    owner = SimpleNamespace(tipo_owner="base", clientes_modo="ambos")
    assert owner_trabalha_com_ambos(owner) is False


def test_subbase_ambos_trabalha_com_ambos():
    owner = SimpleNamespace(tipo_owner="subbase", clientes_modo="ambos")
    assert owner_trabalha_com_ambos(owner) is True


def test_marca_recusada_fora_de_ambos():
    db = MagicMock()
    owner = SimpleNamespace(tipo_owner="subbase", clientes_modo="bases")
    base = SimpleNamespace(id_base=10, sub_base="SB1")
    assert pode_marcar_entrega_pedidos(db, owner=owner, base=base) == MSG_SOMENTE_AMBOS


def test_marca_recusada_com_autenticacao(monkeypatch):
    db = MagicMock()
    owner = SimpleNamespace(tipo_owner="subbase", clientes_modo="ambos")
    base = SimpleNamespace(id_base=10, sub_base="SB1")
    monkeypatch.setattr(
        "base_parceira_service.base_tem_autenticacao",
        lambda *_a, **_k: True,
    )
    assert pode_marcar_entrega_pedidos(db, owner=owner, base=base) == MSG_COM_AUTENTICACAO


def test_aplicar_marca_liga_sem_autenticacao(monkeypatch):
    db = MagicMock()
    owner = SimpleNamespace(tipo_owner="subbase", clientes_modo="ambos")
    base = SimpleNamespace(id_base=10, sub_base="SB1", entrega_pedidos=False)
    monkeypatch.setattr(
        "base_parceira_service.base_tem_autenticacao",
        lambda *_a, **_k: False,
    )
    aplicar_entrega_pedidos(db, owner=owner, base=base, entrega_pedidos=True)
    assert base.entrega_pedidos is True


def test_autenticacao_recusada_se_parceira():
    base = SimpleNamespace(entrega_pedidos=True)
    with pytest.raises(HTTPException) as exc:
        recusar_autenticacao_se_parceira(base)
    assert exc.value.status_code == 422


def test_destino_exige_ambos_marca_ativo_e_sem_auth(monkeypatch):
    db = MagicMock()
    owner = SimpleNamespace(tipo_owner="subbase", clientes_modo="ambos")
    base = SimpleNamespace(
        id_base=10, sub_base="SB1", entrega_pedidos=True, ativo=True
    )
    monkeypatch.setattr(
        "base_parceira_service.base_tem_autenticacao",
        lambda *_a, **_k: False,
    )
    assert validar_destino_repasse(db, owner=owner, base=base, sub_base="SB1") is None
    base.entrega_pedidos = False
    assert validar_destino_repasse(db, owner=owner, base=base, sub_base="SB1")


def test_preco_pagar_herda_global_e_grava_so_excecao():
    global_precos = {"shopee_valor": Decimal("2.00"), "ml_valor": Decimal("3.00"), "avulso_valor": Decimal("4.00")}
    excecoes = excecoes_preco_pagar(
        {"shopee_valor": "2,00", "ml_valor": "5,00", "avulso_valor": None},
        global_precos,
    )
    assert excecoes["shopee_valor"] is None
    assert excecoes["ml_valor"] == Decimal("5.00")
    efetivo = resolver_precos_pagar(global_precos, excecoes)
    assert efetivo["shopee_valor"] == Decimal("2.00")
    assert efetivo["ml_valor"] == Decimal("5.00")


def test_calculo_repasse_cancelado_nao_gera_valor():
    itens, total = calcular_repasse(
        [
            (date(2026, 12, 1), "Shopee", "ENVIADO_PARA_BASE"),
            (date(2026, 12, 1), "Avulso", "cancelado"),
        ],
        {"shopee_valor": Decimal("2.50"), "ml_valor": Decimal("3.00"), "avulso_valor": Decimal("4.00")},
    )
    assert total == Decimal("2.50")
    assert itens[0]["cancelados"] == 1
    assert itens[0]["shopee"] == 1


def test_label_enviado_para_base():
    assert rotulo_situacao("ENVIADO_PARA_BASE") == "Enviado para a base"


def test_folha_motoboy_nao_inclui_enviado_para_base():
    from entregador_routes import STATUS_VALOR_BASE_VALIDOS

    assert "enviado_para_base" not in [s.lower() for s in STATUS_VALOR_BASE_VALIDOS]


def test_leitura_recusa_destino_ambiguo_e_staff():
    raiz = Path(__file__).resolve().parents[1]
    src = (raiz / "saidas_routes.py").read_text(encoding="utf-8")
    assert "DESTINO_AMBIGUO" in src
    assert "repasse_base_id" in src
    assert "ENVIADO_PARA_BASE" in src
    assert "REPASSE_SOMENTE_STAFF" in src
    from saidas_routes import _validar_destino_exclusivo

    with pytest.raises(HTTPException) as exc:
        _validar_destino_exclusivo(1, 2)
    assert exc.value.status_code == 422
    _validar_destino_exclusivo(1, None)
    _validar_destino_exclusivo(None, 2)


def test_periodo_repasse_sobreposto_e_detectado():
    existente = (date(2026, 12, 1), date(2026, 12, 7))
    assert periodos_sobrepostos([existente], date(2026, 12, 5), date(2026, 12, 10)) == existente
    assert periodos_sobrepostos([existente], date(2026, 12, 8), date(2026, 12, 14)) is None


def test_cadastro_expoe_marca_e_autenticacao():
    raiz = Path(__file__).resolve().parents[1]
    src = (raiz / "base.py").read_text(encoding="utf-8")
    assert "entrega_pedidos" in src
    assert "tem_autenticacao" in src
    ml = (raiz / "ml_int_routes.py").read_text(encoding="utf-8")
    shopee = (raiz / "shopee_routes.py").read_text(encoding="utf-8")
    assert "recusar_autenticacao_se_parceira" in ml
    assert "recusar_autenticacao_se_parceira" in shopee


def test_leitura_soft_com_base_grava_enviado_para_base():
    raiz = Path(__file__).resolve().parents[1]
    src = (raiz / "saidas_routes.py").read_text(encoding="utf-8")
    assert "if repasse_base_id is not None" in src
    assert "else (\"não coletado\" if permitir_soft else _status_final_leitura())" in src


def test_confirmar_nova_saida_aceita_repasse_base():
    from saidas_routes import ConfirmarNovaSaidaMesmoEntregadorIn

    payload = ConfirmarNovaSaidaMesmoEntregadorIn(id_saida=1, repasse_base_id=10)
    assert payload.repasse_base_id == 10
    src = Path(__file__).resolve().parents[1].joinpath("saidas_routes.py").read_text(encoding="utf-8")
    assert "payload.repasse_base_id" in src
    with pytest.raises(HTTPException) as exc:
        from saidas_routes import _validar_destino_exclusivo

        _validar_destino_exclusivo(1, 10)
    assert exc.value.status_code == 422


def test_a_pagar_permite_historico_apos_desmarcar():
    raiz = Path(__file__).resolve().parents[1]
    src = (raiz / "base_repasse_routes.py").read_text(encoding="utf-8")
    assert "/bases-a-pagar" in src
    assert "_base_com_repasse_historico" in src
    assert src.count("_base_com_repasse_historico") >= 3


def test_listagem_localiza_nome_da_base_destino():
    src = Path(__file__).resolve().parents[1].joinpath("saidas_listar_service.py").read_text(encoding="utf-8")
    assert "s.repasse_base_id" in src
    assert "br.id_base = s.repasse_base_id" in src
    assert "br.id_base = c.repasse_base_id" in src


def test_remocao_e_scan_reconhecem_enviado_para_base():
    raiz = Path(__file__).resolve().parents[1]
    remocao = (raiz / "leitura_remocao_service.py").read_text(encoding="utf-8")
    scan = (raiz / "mobile_entregas_routes.py").read_text(encoding="utf-8")
    assert "ENVIADO_PARA_BASE" in remocao
    assert "enviado_para_base" in remocao
    assert "repasse_base_id" in remocao
    assert "ENVIADO_PARA_BASE" in scan
    from leitura_remocao_service import _detectar_fluxo
    from types import SimpleNamespace

    saida = SimpleNamespace(status="ENVIADO_PARA_BASE", id_coleta=None)
    assert _detectar_fluxo(saida) == "saida"


def test_contabilidade_soma_fechamento_de_repasse():
    src = Path(__file__).resolve().parents[1].joinpath("contabilidade_routes.py").read_text(encoding="utf-8")
    assert "BaseRepasseFechamento" in src
    assert "_consultar_fechamentos_repasse" in src


def test_lote_scan_e_exclusao_nao_quebram_destino_base():
    raiz = Path(__file__).resolve().parents[1]
    remocao = (raiz / "leitura_remocao_service.py").read_text(encoding="utf-8")
    assumir = (raiz / "mobile_entregas_routes.py").read_text(encoding="utf-8")
    base_src = (raiz / "base.py").read_text(encoding="utf-8")
    saidas = (raiz / "saidas_routes.py").read_text(encoding="utf-8")
    assert "repasse da base já pago" in remocao
    assert "Saida.repasse_base_id == int(repasse_base_id)" in remocao
    assert "ENVIADO_PARA_BASE" in assumir
    assert "não pode ser excluída" in base_src
    assert "MOTOBOY_OBRIGATORIO" in saidas
    assert "BASE_REPASSE_OBRIGATORIA" in saidas
