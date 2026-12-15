"""Testes da importação de coletas via CSV/Excel."""
from __future__ import annotations

import io
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret")

import pytest
from fastapi import HTTPException
from openpyxl import Workbook

from coleta_import_address import separar_endereco
from coleta_import_service import (
    ACAO_ERRO,
    ACAO_IMPORTAR,
    ACAO_PULAR,
    _servico_exibicao,
    classificar_linhas,
    classificar_pacote,
    confirmar_importacao,
    ler_linhas_arquivo,
)


def _xlsx_bytes(rows):
    wb = Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_classificar_pacote_shopee_e_flex():
    codigo, key, _ = classificar_pacote("BR2605028160169")
    assert key == "shopee"
    assert codigo == "BR2605028160169"

    codigo, key, _ = classificar_pacote("48805217320")
    assert key == "mercado_livre"
    assert codigo == "48805217320"


def test_classificar_pacote_desconhecido_vira_avulso():
    codigo, key, exib = classificar_pacote("XYZ123456789")
    assert codigo is None
    assert key == "avulso"
    assert exib == "XYZ123456789"


def test_classificar_pacote_rte_e_avulso_gerado_mantem_codigo():
    codigo, key, exib = classificar_pacote("RTE123456789012")
    assert key == "avulso"
    assert codigo == "RTE123456789012"
    assert exib == "RTE123456789012"

    codigo, key, exib = classificar_pacote("AVULSO-ABC-0001")
    assert key == "avulso"
    assert codigo == "AVULSO-ABC-0001"
    assert exib == "AVULSO-ABC-0001"


def test_classificar_pacote_telefone_mantem_codigo():
    # Telefone BR reconhecido pelo normalizador deve ir para lookup, não gerar AVULSO-*.
    codigo, key, exib = classificar_pacote("11987654321")
    assert key == "avulso"
    assert codigo is not None
    assert codigo == exib


def test_ler_csv_logmanager():
    csv_text = (
        "Pacote,Endereço,Cliente,Status,Status atual,Data\n"
        "48805217320,Rua Guaira 319 Jardim Santa Helena Itaquaquecetuba - SP 08570790,Thalis Silva,EM ROTA,ENTREGUE,2026-12-12\n"
        "BR2605028160169,Rua Itatiba 71 Jardim do Carmo Itaquaquecetuba - SP 08577670,Aguinaldo,EM ROTA,EM ROTA,2026-12-12\n"
    )
    rows = ler_linhas_arquivo(csv_text.encode("utf-8"), "log.csv")
    assert len(rows) == 2
    assert rows[0]["pacote"] == "48805217320"
    assert "Itaquaquecetuba" in rows[0]["endereco"]
    assert rows[0]["cliente"] == "Thalis Silva"


def test_ler_xlsx_exige_pacote():
    content = _xlsx_bytes([["Cliente", "Endereço"], ["A", "Rua 1"]])
    with pytest.raises(HTTPException) as exc:
        ler_linhas_arquivo(content, "x.xlsx")
    assert exc.value.status_code == 400


def test_separar_endereco_com_cep_mock():
    with patch(
        "coleta_import_address.consultar_cep",
        return_value={
            "cep": "08570790",
            "logradouro": "Rua Guaíra",
            "bairro": "Jardim Santa Helena",
            "localidade": "Itaquaquecetuba",
            "uf": "SP",
            "fonte": "viacep",
        },
    ):
        end = separar_endereco(
            "Rua Guaíra 319 Jardim Santa Helena Itaquaquecetuba - SP 08570790",
            consultar=True,
        )
    assert end.rua == "Rua Guaíra"
    assert end.numero == "319"
    assert end.bairro == "Jardim Santa Helena"
    assert end.cidade == "Itaquaquecetuba"
    assert end.estado == "SP"
    assert end.cep == "08570-790"
    assert end.completo is True


def test_separar_endereco_numero_letra():
    with patch(
        "coleta_import_address.consultar_cep",
        return_value={
            "cep": "08587240",
            "logradouro": "Rua Serra do Ouro Branco",
            "bairro": "Jardim Amaral",
            "localidade": "Itaquaquecetuba",
            "uf": "SP",
            "fonte": "viacep",
        },
    ):
        end = separar_endereco(
            "Rua Serra do Ouro Branco  18-A Jardim Amaral Casa dos Fundos. Itaquaquecetuba - SP 08587240",
            consultar=True,
        )
    assert end.numero == "18-A"
    assert end.bairro == "Jardim Amaral"
    assert end.completo is True


def test_classificar_linhas_pula_duplicado_no_arquivo():
    db = MagicMock()
    db.scalars.return_value.all.return_value = []
    with patch("coleta_import_service.resolve_campos_ativos", return_value=[]), patch(
        "coleta_import_service.separar_endereco",
        return_value=SimpleNamespace(
            as_dict=lambda: {"completo": True, "cep": "08570-790", "endereco_formatado": "x"},
            cep="08570-790",
            completo=True,
        ),
    ):
        result = classificar_linhas(
            db,
            sub_base="SB1",
            base_nome="BASE A",
            linhas=[
                {
                    "pacote": "BR2605028160169",
                    "endereco": "Rua A 1 Cidade - SP 08570790",
                    "cliente": "A",
                },
                {
                    "pacote": "BR2605028160169",
                    "endereco": "Rua A 1 Cidade - SP 08570790",
                    "cliente": "A",
                },
            ],
            consultar_cep=False,
        )
    assert result["total_importar"] == 1
    assert result["total_pular"] == 1
    assert result["linhas"][0]["acao"] == ACAO_IMPORTAR
    assert result["linhas"][1]["acao"] == ACAO_PULAR


def test_classificar_linhas_avulso_sem_campo_pacote_erro():
    db = MagicMock()
    db.scalars.return_value.all.return_value = []
    campo = SimpleNamespace(
        chave="cliente",
        label="Cliente",
        tipo="texto",
        obrigatorio=False,
        usar_na_identificacao=True,
    )
    with patch("coleta_import_service.resolve_campos_ativos", return_value=[campo]), patch(
        "coleta_import_service.separar_endereco",
        return_value=SimpleNamespace(
            as_dict=lambda: {"completo": False, "cep": "", "endereco_formatado": ""},
            cep="",
            completo=False,
        ),
    ):
        result = classificar_linhas(
            db,
            sub_base="SB1",
            base_nome="BASE A",
            linhas=[{"pacote": "XYZ999", "endereco": "", "cliente": "Fulano"}],
            consultar_cep=False,
        )
    assert result["linhas"][0]["acao"] == ACAO_ERRO
    assert "pacote" in (result["linhas"][0]["motivo"] or "").lower()


def test_classificar_linhas_avulso_com_campo_pacote():
    db = MagicMock()
    db.scalars.return_value.all.return_value = []
    campos = [
        SimpleNamespace(
            id=1,
            chave="pacotes_planilha",
            label="Pacotes (planilha)",
            tipo="texto",
            obrigatorio=True,
            usar_na_identificacao=True,
            opcoes_json=None,
        ),
        SimpleNamespace(
            id=2,
            chave="cliente",
            label="Cliente",
            tipo="texto",
            obrigatorio=False,
            usar_na_identificacao=True,
            opcoes_json=None,
        ),
        SimpleNamespace(
            id=3,
            chave="cep",
            label="CEP",
            tipo="cep",
            obrigatorio=False,
            usar_na_identificacao=True,
            opcoes_json=None,
        ),
    ]
    with patch("coleta_import_service.resolve_campos_ativos", return_value=campos), patch(
        "coleta_import_service.separar_endereco",
        return_value=SimpleNamespace(
            as_dict=lambda: {
                "completo": True,
                "cep": "01310-100",
                "endereco_formatado": "Rua X, 1",
            },
            cep="01310-100",
            completo=True,
        ),
    ):
        result = classificar_linhas(
            db,
            sub_base="SB1",
            base_nome="BASE A",
            linhas=[
                {
                    "pacote": "XYZ999",
                    "endereco": "Rua X 1 Centro Sao Paulo - SP 01310100",
                    "cliente": "Maria",
                }
            ],
            consultar_cep=False,
        )
    row = result["linhas"][0]
    assert row["acao"] == ACAO_IMPORTAR
    assert row["servico_key"] == "avulso"
    assert row["campos_avulso"]["pacotes_planilha"] == "XYZ999"
    assert row["campos_avulso"]["cliente"] == "Maria"
    assert row["campos_avulso"]["cep"] == "01310-100"


def test_servico_exibicao_canonico():
    assert _servico_exibicao("shopee", "shopee") == "Shopee"
    assert _servico_exibicao("mercado_livre", "Mercado Livre") == "Mercado Livre"
    assert _servico_exibicao("avulso", "avulso") == "Avulso"
    assert _servico_exibicao("mercado_livre", None) == "Mercado Livre"


def test_confirmar_sem_gravacao_retorna_itens_gravados_vazio():
    from datetime import date

    db = MagicMock()
    db.scalar.side_effect = [
        SimpleNamespace(shopee=1, ml=1, avulso=1),  # BasePreco
        SimpleNamespace(valor=0),  # Owner
        None,  # ColetaExecucao (empty path)
    ]
    user = SimpleNamespace(id=1, username="op")
    with patch("coleta_import_service.exigir_modo"), patch(
        "coleta_import_service.resolve_campos_ativos", return_value=[]
    ), patch(
        "coleta_import_service.classificar_linhas",
        return_value={
            "linhas": [{"acao": ACAO_PULAR, "servico_key": "shopee", "pacote": "BR1"}],
            "total_pular": 1,
            "total_erro": 0,
            "total_flex": 0,
            "total_shopee": 0,
            "total_avulso": 0,
            "total_importar": 0,
            "enderecos_completos": 0,
            "enderecos_incompletos": 0,
        },
    ), patch(
        "coleta_import_service.obter_totais_por_nome_base",
        return_value={"total": 0, "shopee": 0, "mercado_livre": 0, "avulso": 0},
    ), patch(
        "coleta_import_service.resolver_base",
        side_effect=HTTPException(status_code=404, detail="base"),
    ):
        result = confirmar_importacao(
            db,
            current_user=user,
            sub_base="SB1",
            base_nome="BASE A",
            data_operacao=date(2026, 12, 14),
            linhas=[{"acao": ACAO_PULAR, "pacote": "BR1"}],
        )
    assert result["itens_gravados"] == []
    assert result["id_saidas"] == []
    assert result["inseridos"] == 0
