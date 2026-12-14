"""Testes do catálogo e cálculo NPS da pesquisa (PRD-021)."""
from __future__ import annotations

from pesquisa_catalogo import (
    calcular_nps,
    campanha_aberta,
    nps_faixa,
    payload_publico,
    validar_respostas,
)


def test_nps_faixa():
    assert nps_faixa(10) == "promotor"
    assert nps_faixa(9) == "promotor"
    assert nps_faixa(8) == "neutro"
    assert nps_faixa(7) == "neutro"
    assert nps_faixa(6) == "detrator"
    assert nps_faixa(0) == "detrator"


def test_calcular_nps_oficial():
    # 2 promotores, 1 neutro, 1 detrator => 50% - 25% = 25
    out = calcular_nps([10, 9, 7, 3])
    assert out["total"] == 4
    assert out["promotores"] == 2
    assert out["neutros"] == 1
    assert out["detratores"] == 1
    assert out["nps"] == 25.0
    assert out["distribuicao"]["10"] == 1
    assert out["distribuicao"]["9"] == 1


def test_calcular_nps_vazio():
    out = calcular_nps([])
    assert out["total"] == 0
    assert out["nps"] is None


def test_payload_publico_admin_aberto():
    data = payload_publico("admin")
    assert data["status"] in ("aberta", "encerrada")
    assert data["campanha"]["perfil"] == "admin"
    assert "privacidade" in data["textos"]
    if data["status"] == "aberta":
        assert data["questionario"]["passos"]
        assert campanha_aberta() is True


def test_validar_admin_caminho_feliz():
    respostas = {
        "A1": {"id": "cuido_operacao"},
        "A2": 10,
        "A3": "Ótimo sistema",
        "A4": {"id": "muito_satisfeito"},
        "A5": {"id": "facil"},
        "A6": [{"id": "facilidade"}, {"id": "gestao"}],
        "A7": [{"id": "nenhuma"}],
        "A9": [{"id": "nada"}],
        "A18": {"id": "nao"},
        "A21": {"id": "web"},
        "A10": [{"id": "ios"}, {"id": "assistente_wa"}, {"id": "roteirizacao"}],
        "A11": {"id": "quase_nunca"},
        "A15": "",
        "A16": {"id": "agora_nao"},
    }
    limpo, erro = validar_respostas("admin", respostas)
    assert erro is None
    assert limpo["A2"] == 10
    assert limpo["A2_faixa"] == "promotor"
    assert limpo["A6_faixa"] == "promotor"
    assert "A8" not in limpo
    assert "A12" not in limpo
    assert "A17" not in limpo


def test_validar_admin_whatsapp_condicional():
    respostas = {
        "A1": {"id": "cuido_e_opero"},
        "A2": 4,
        "A4": {"id": "insatisfeito"},
        "A5": {"id": "dificil"},
        "A6": [{"id": "desempenho"}],
        "A7": [{"id": "fechamento"}, {"id": "outra", "texto": " demora no fechamento "}],
        "A8": {"id": "quase_todo_dia"},
        "A9": [{"id": "planilha"}, {"id": "whatsapp"}],
        "A18": {"id": "sim"},
        "A19": [{"id": "complicado"}, {"id": "caro"}],
        "A20": [{"id": "relatorios"}, {"id": "outra", "texto": " dashboard claro "}],
        "A21": {"id": "ambos"},
        "A10": [{"id": "fechamento_auto"}],
        "A11": {"id": "varias_dia"},
        "A12": {"id": "mais_1h"},
        "A13": [{"id": "administracao"}],
        "A14": [{"id": "entregue"}, {"id": "comprovante"}],
        "A16": {"id": "sim"},
        "A17": "11999998888",
    }
    limpo, erro = validar_respostas("admin", respostas)
    assert erro is None
    assert limpo["A2_faixa"] == "detrator"
    assert limpo["A17"] == "11999998888"
    assert limpo["A7"][1]["texto"] == "demora no fechamento"
    assert limpo["A18"]["id"] == "sim"
    assert limpo["A20"][1]["texto"] == "dashboard claro"


def test_validar_outra_sem_texto():
    respostas = {
        "A1": {"id": "cuido_operacao"},
        "A2": 8,
        "A4": {"id": "satisfeito"},
        "A5": {"id": "facil"},
        "A6": [{"id": "suporte"}],
        "A7": [{"id": "outra"}],
        "A9": [{"id": "nada"}],
        "A18": {"id": "nao"},
        "A21": {"id": "web"},
        "A10": [{"id": "ios"}],
        "A11": {"id": "quase_nunca"},
        "A16": {"id": "agora_nao"},
    }
    limpo, erro = validar_respostas("admin", respostas)
    assert limpo == {} or erro
    assert erro is not None
    assert "Outra" in erro or "outra" in erro.lower() or "Descreva" in erro


def test_validar_motoboy_quase_nao_uso():
    respostas = {
        "M1": {"id": "android"},
        "M2": {"id": "quase_nao"},
        "M3": {"id": "base_nao_pede"},
        "M4": 7,
        "M7": {"id": "mais_ou_menos"},
        "M8": {"id": "tanto_faz"},
        "M9": [{"id": "nada"}],
        "M10": [{"id": "nao"}],
        "M11": [{"id": "offline"}, {"id": "ios"}, {"id": "mapa"}],
        "M13": {"id": "agora_nao"},
    }
    limpo, erro = validar_respostas("motoboy", respostas)
    assert erro is None
    assert "M6" not in limpo
    assert limpo["M3"]["id"] == "base_nao_pede"
    # opção iPhone não deve ser aceita com Android — se enviada, falha
    bad = dict(respostas)
    bad["M3"] = {"id": "iphone"}
    limpo2, erro2 = validar_respostas("motoboy", bad)
    assert erro2 is not None


def test_validar_exclusiva_com_outra():
    respostas = {
        "M1": {"id": "iphone"},
        "M2": {"id": "todo_dia"},
        "M4": 9,
        "M6": [{"id": "ver_entregas"}],
        "M7": {"id": "facil"},
        "M8": {"id": "ajuda"},
        "M9": [{"id": "nada"}, {"id": "lento"}],
        "M10": [{"id": "nao"}],
        "M11": [{"id": "ios"}],
        "M13": {"id": "agora_nao"},
    }
    limpo, erro = validar_respostas("motoboy", respostas)
    assert erro is not None


def test_validar_admin_outros_sistemas_exige_followups():
    respostas = {
        "A1": {"id": "cuido_operacao"},
        "A2": 9,
        "A4": {"id": "satisfeito"},
        "A5": {"id": "facil"},
        "A6": [{"id": "facilidade"}],
        "A7": [{"id": "nenhuma"}],
        "A9": [{"id": "nada"}],
        "A18": {"id": "sim"},
        "A21": {"id": "app"},
        "A10": [{"id": "fechamento_auto"}],
        "A11": {"id": "quase_nunca"},
        "A16": {"id": "agora_nao"},
    }
    limpo, erro = validar_respostas("admin", respostas)
    assert erro is not None
    assert "A19" in erro or "A20" in erro


def test_payload_versao_1_1_0():
    data = payload_publico("admin")
    assert data["campanha"]["versao"] == "1.1.0"
    if data["status"] != "aberta":
        return
    ids = {
        q["id"]
        for passo in data["questionario"]["passos"]
        for q in passo["perguntas"]
    }
    assert {"A18", "A19", "A20", "A21"}.issubset(ids)
    a10 = next(
        q
        for passo in data["questionario"]["passos"]
        for q in passo["perguntas"]
        if q["id"] == "A10"
    )
    fechamento = next(o for o in a10["opcoes"] if o["id"] == "fechamento_auto")
    assert "fechamento" in fechamento["label"].lower()
    assert "cobrança" in fechamento["label"].lower() or "cobranca" in fechamento["label"].lower()
    m10 = next(
        q
        for passo in payload_publico("motoboy")["questionario"]["passos"]
        for q in passo["perguntas"]
        if q["id"] == "M10"
    )
    assert any(o["id"] == "baixa_plataforma" for o in m10["opcoes"])
