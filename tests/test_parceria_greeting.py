from datetime import date
from types import SimpleNamespace

from parceria_greeting import (
    build_parceria_greeting,
    proximo_marco_parceria,
    resolve_parceria_alertas_root,
    resolve_parceria_payload,
)


def _owner(**kwargs):
    data = {
        "id_owner": 1,
        "sub_base": "Giro Express",
        "username": "giro",
        "nome_fantasia": None,
        "ativo": True,
        "teste": False,
        "criado_em": date(2025, 11, 17),
    }
    data.update(kwargs)
    return SimpleNamespace(**data)


def test_sem_data_nao_gera_marco():
    assert proximo_marco_parceria(None, hoje=date(2026, 12, 19)) is None
    assert resolve_parceria_payload(None, 1, sub_base="Giro Express") is None


def test_zero_anos_nao_celebra_no_dia_da_criacao():
    criado = date(2026, 12, 19)
    marco = proximo_marco_parceria(criado, hoje=date(2026, 12, 19))
    assert marco == (date(2027, 12, 19), 1)
    assert resolve_parceria_payload(criado, 1, hoje=date(2026, 12, 19), sub_base="Nova") is None


def test_primeiro_aniversario_no_dia():
    criado = date(2025, 11, 17)
    payload = resolve_parceria_payload(
        criado, 1, hoje=date(2026, 11, 17), sub_base="Giro Express"
    )
    assert payload is not None
    assert payload.titulo == "1 ano de parceria com o Rotevo!"
    assert "Giro Express" in payload.mensagem
    assert payload.botao == "Acessar meu painel"


def test_giro_depois_do_primeiro_ano_proxima_em_2027():
    criado = date(2025, 11, 17)
    marco = proximo_marco_parceria(criado, hoje=date(2026, 12, 19))
    assert marco == (date(2027, 11, 17), 2)
    assert resolve_parceria_payload(criado, 1, hoje=date(2026, 12, 19), sub_base="Giro Express") is None


def test_29_fevereiro_em_ano_nao_bissexto():
    criado = date(2024, 2, 29)
    marco = proximo_marco_parceria(criado, hoje=date(2026, 2, 28))
    assert marco == (date(2026, 2, 28), 2)
    assert resolve_parceria_payload(criado, 2, hoje=date(2026, 2, 28), sub_base="Bissexto") is not None
    assert resolve_parceria_payload(criado, 2, hoje=date(2026, 2, 27), sub_base="Bissexto") is None


def test_roles_fora_da_felicitacao():
    criado = date(2025, 11, 17)
    hoje = date(2026, 11, 17)
    assert resolve_parceria_payload(criado, 0, hoje=hoje, sub_base="Giro Express") is None
    assert resolve_parceria_payload(criado, 4, hoje=hoje, sub_base="Giro Express") is None
    assert resolve_parceria_payload(criado, 2, hoje=hoje, sub_base="Giro Express").botao == "Começar meu dia"


def test_owner_teste_ou_inativo_sem_felicitacao():
    criado = date(2025, 11, 17)
    hoje = date(2026, 11, 17)
    assert resolve_parceria_payload(criado, 1, hoje=hoje, ativo=False, sub_base="Giro Express") is None
    assert resolve_parceria_payload(criado, 1, hoje=hoje, teste=True, sub_base="Giro Express") is None


def test_alerta_root_somente_nos_marcos():
    owner = _owner()
    # 17/11/2026 menos 30 dias = 18/10/2026
    alertas = resolve_parceria_alertas_root([owner], 0, hoje=date(2026, 10, 18))
    assert alertas is not None
    assert len(alertas.itens) == 1
    assert alertas.itens[0].dias_restantes == 30
    assert alertas.itens[0].anos == 1
    assert resolve_parceria_alertas_root([owner], 0, hoje=date(2026, 10, 19)) is None
    assert resolve_parceria_alertas_root([owner], 1, hoje=date(2026, 10, 18)) is None


def test_alerta_root_agrupa_marcos_diferentes_no_mesmo_dia():
    giro = _owner(id_owner=1, sub_base="Giro Express", criado_em=date(2025, 11, 17))
    # 30 dias antes de 17/11/2026 = 18/10/2026
    # outro owner com 10 dias: aniversário 28/10/2026, criado 28/10/2025
    outro = _owner(
        id_owner=2,
        sub_base="Outra",
        criado_em=date(2025, 10, 28),
    )
    alertas = resolve_parceria_alertas_root([giro, outro], 0, hoje=date(2026, 10, 18))
    assert alertas is not None
    nomes = [item.nome for item in alertas.itens]
    assert nomes == ["Outra", "Giro Express"]
    assert [item.dias_restantes for item in alertas.itens] == [10, 30]


def test_alerta_ignora_teste_inativo_e_sem_data():
    owners = [
        _owner(id_owner=1, teste=True),
        _owner(id_owner=2, ativo=False, sub_base="Inativa"),
        _owner(id_owner=3, criado_em=None, sub_base="Sem data"),
    ]
    assert resolve_parceria_alertas_root(owners, 0, hoje=date(2026, 10, 18)) is None


def test_texto_n_anos():
    g = build_parceria_greeting(2, 3, nome="WS Ligeirinho")
    assert g.titulo == "2 anos de parceria com o Rotevo!"
    assert "WS Ligeirinho" in g.mensagem
    assert g.botao == "Começar meu dia"
