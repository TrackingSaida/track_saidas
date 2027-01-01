"""Menu: Etiquetas fora do menu; Autenticação permanece base_only para admin."""
from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret")

from routes_ui import menu_for_role


def _labels(menu) -> list[str]:
    out: list[str] = []
    for section in menu:
        for item in section.get("items") or []:
            out.append(item.get("label") or "")
    return out


def _groups(menu, section_name: str) -> set[str]:
    found = set()
    for section in menu:
        if (section.get("section") or "") != section_name:
            continue
        for item in section.get("items") or []:
            g = item.get("group")
            if g:
                found.add(g)
    return found


def test_menu_gerar_etiqueta_removido_subbase_admin():
    assert "Gerar Etiqueta" not in _labels(menu_for_role(1, tipo_owner="subbase"))


def test_menu_gerar_etiqueta_removido_base_operador():
    assert "Gerar Etiqueta" not in _labels(menu_for_role(2, tipo_owner="base"))


def test_menu_gerar_etiqueta_removido_root():
    assert "Gerar Etiqueta" not in _labels(menu_for_role(0, tipo_owner="subbase"))


def test_menu_acompanhamento_direto_sem_grupo():
    menu = menu_for_role(1, tipo_owner="subbase")
    op = next(s for s in menu if s["section"] == "Operação")
    acomp = next(i for i in op["items"] if i["label"] == "Acompanhamento do Dia")
    assert not acomp.get("group")


def test_menu_operacao_grupos_scanner_consultas():
    groups = _groups(menu_for_role(1, tipo_owner="subbase", entrada_obrigatoria=True), "Operação")
    assert "scanner" in groups
    assert "consultas" in groups
    assert "etiquetas" not in groups
    assert "leituras" not in groups


def test_menu_labels_pedidos_e_painel_admin():
    labels = _labels(menu_for_role(0, tipo_owner="subbase"))
    assert "Pedidos" in labels
    assert "Painel admin" in labels
    assert "Pesquisas" in labels
    assert "Cobrança de contas" in labels
    assert "Contas" in labels
    assert "Registros Gerais" not in labels
    assert "Cobrança de Owners" not in labels


def test_menu_pesquisas_somente_root():
    assert "Pesquisas" in _labels(menu_for_role(0, tipo_owner="subbase"))
    assert "Pesquisas" not in _labels(menu_for_role(1, tipo_owner="subbase"))


def test_menu_financeiro_grupo_entregas():
    groups = _groups(menu_for_role(1, tipo_owner="subbase"), "Financeiro")
    assert "entregas" in groups
    assert "saidas" not in groups


def test_menu_fechamento_bases_vira_sellers_quando_base():
    labels = _labels(menu_for_role(1, tipo_owner="base", ignorar_coleta=False))
    # coleta_only items só aparecem se ignorar_coleta=False; bases/fechamento dependem de coleta
    assert "Fechamento de sellers" in labels or "Sellers" in labels


def test_menu_autenticacao_oculto_subbase_admin():
    """Autenticação some quando a operação trabalha só com bases."""
    assert "Autenticação" not in _labels(menu_for_role(1, tipo_owner="subbase"))
    assert "Autenticação" not in _labels(menu_for_role(1, tipo_owner="subbase", clientes_modo="bases"))


def test_menu_autenticacao_visivel_base_admin():
    assert "Autenticação" in _labels(menu_for_role(1, tipo_owner="base"))
    assert "Autenticação" in _labels(menu_for_role(1, tipo_owner="subbase", clientes_modo="sellers"))
    assert "Autenticação" in _labels(menu_for_role(1, tipo_owner="subbase", clientes_modo="ambos"))


def test_menu_labels_modo_ambos_usa_cliente():
    labels = _labels(menu_for_role(1, tipo_owner="subbase", clientes_modo="ambos", ignorar_coleta=False))
    assert "Clientes" in labels or "Fechamento de clientes" in labels
