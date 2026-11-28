# =============================
# routes_ui.py  (VERSÃO AJUSTADA E FINAL)
# =============================

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from auth import get_current_user
from models import User


# =============================
# DEFINIÇÃO DO MENU
# =============================

MENU_DEFS = [
    {
        "section": "Operação",
        "icon": "ri-motorbike-line",
        "roles": [0, 1, 2, 3],
        "items": [
            {
                "label": "Acompanhamento do Dia",
                "href": "tracking-acompanhamento.html",
                "roles": [0, 1, 2, 3],
                "icon": "ri-pulse-line",
            },
            {
                "label": "Coletas",
                "href": "tracking-coleta-leitura.html",
                "roles": [0, 1, 2, 3],
                "group": "scanner",
                "icon": "ri-inbox-archive-line",
                "coleta_only": True,
            },
            {
                "label": "Saídas",
                "href": "tracking-leitura.html",
                "roles": [0, 1, 2, 3],
                "group": "scanner",
                "icon": "ri-logout-box-r-line",
            },
            {
                "label": "Entrada",
                "href": "tracking-entrada-leitura.html",
                "roles": [0, 1, 2, 3],
                "group": "scanner",
                "icon": "ri-login-box-line",
                "entrada_only": True,
            },
            {
                "label": "Pedidos",
                "href": "tracking-registros.html",
                "roles": [0, 1, 2, 3],
                "group": "consultas",
                "icon": "ri-file-list-3-line",
            },
            {
                "label": "Coletas",
                "href": "tracking-coletas-operacao.html",
                "roles": [0, 1, 2, 3],
                "group": "consultas",
                "icon": "ri-truck-line",
                "coleta_only": True,
            },
            {
                "label": "Conferência de saída",
                "href": "tracking-conferencia-saida.html",
                "roles": [0, 1, 2, 3],
                "group": "consultas",
                "icon": "ri-checkbox-circle-line",
                "conferencia_only": True,
            },
            {
                "label": "Avisos da base",
                "href": "tracking-avisos.html",
                "roles": [0, 1],
                "group": "consultas",
                "icon": "ri-megaphone-line",
            },
        ]
    },
    {
        "section": "Financeiro",
        "icon": "ri-money-dollar-circle-line",
        "roles": [0, 1],
        "items": [
            {
                "label": "Fechamento de motoboys",
                "href": "tracking-entregadores-resumo.html",
                "roles": [0, 1],
                "group": "entregas",
                "icon": "ri-calendar-check-line",
            },
            {
                "label": "A pagar",
                "href": "tracking-entregadores-a-pagar.html",
                "roles": [0, 1],
                "group": "entregas",
                "icon": "ri-hand-coin-line",
            },
            {
                "label": "Fechamento de bases",
                "href": "tracking-coletas-resumo.html",
                "roles": [0, 1],
                "coleta_only": True,
                "group": "coletas",
                "icon": "ri-building-2-line",
            },
            {
                "label": "A receber",
                "href": "tracking-bases-a-receber.html",
                "roles": [0, 1],
                "coleta_only": True,
                "group": "coletas",
                "icon": "ri-wallet-3-line",
            },
            {
                "label": "Contabilidade",
                "href": "tracking-contabilidade.html",
                "roles": [0, 1],
                "icon": "ri-calculator-line",
            },
            {
                "label": "Cobrança de contas",
                "href": "tracking-cobranca-owners.html",
                "roles": [0],
                "icon": "ri-bill-line",
            },
        ]
    },
    {
        "section": "Indicadores",
        "icon": "ri-dashboard-2-line",
        "roles": [0, 1, 2, 3],
        "items": [
            {"label": "Painel admin", "href": "dashboard-admin.html", "roles": [0], "icon": "ri-bar-chart-box-line"},
            {"label": "Visão 360", "href": "dashboard-visao-360.html", "roles": [0, 1], "visao360_only": True, "icon": "ri-radar-line"},
            {"label": "Coletas", "href": "dashboard-coletas.html", "roles": [0, 1], "coleta_only": True, "icon": "ri-pie-chart-2-line"},
            {"label": "Saídas", "href": "dashboard-saidas.html", "roles": [0, 1], "icon": "ri-line-chart-line"},
            {"label": "Financeiro", "href": "dashboard-financeiro.html", "roles": [0, 1], "icon": "ri-funds-line"},
        ]
    },

    {
        "section": "Cadastros",
        "icon": "ri-user-settings-line",
        "roles": [0, 1],
        "items": [
            {"label": "Bases", "href": "tracking-base.html", "roles": [0, 1], "coleta_only": True, "icon": "ri-building-line"},
            {"label": "Usuários", "href": "tracking-usuarios.html", "roles": [0, 1], "icon": "ri-team-line"},
            {"label": "Preços de entrega", "href": "tracking-valores-entrega.html", "roles": [0, 1], "icon": "ri-price-tag-3-line"},
            {"label": "Autenticação", "href": "tracking-autenticacao.html", "roles": [0, 1], "base_only": True, "base_only_roles": [1], "icon": "ri-shield-keyhole-line"},
            {"label": "Aniversariantes", "href": "tracking-aniversariantes.html", "roles": [0, 1], "icon": "ri-cake-2-line"},
        ]
    },
    {
        "section": "Configuração",
        "icon": "ri-settings-3-line",
        "roles": [0, 1],
        "items": [
            {"label": "Políticas gerais", "href": "tracking-politicas-gerais.html", "roles": [0, 1], "icon": "ri-file-text-line"},
            {"label": "Comprovante de entrega", "href": "tracking-campos-obrigatorios-servico.html", "roles": [0, 1], "icon": "ri-image-line"},
            {"label": "Campos do avulso", "href": "tracking-campos-avulso.html", "roles": [0, 1], "icon": "ri-input-field"},
            {"label": "Guia do usuário", "href": "tracking-guia-usuario.html", "roles": [0, 1], "icon": "ri-book-open-line"},
            {"label": "Contas", "href": "admin-owners.html", "roles": [0], "icon": "ri-bank-card-line"},
        ]
    },
]


# =============================
# FUNÇÃO QUE MONTA MENU FINAL
# =============================

def _menu_label_for_owner(item_label: str, tipo_owner: str) -> str:
    """Quando owner é BASE, troca labels Base -> Seller nas entradas do menu."""
    if (tipo_owner or "").strip().lower() != "base":
        return item_label
    if item_label == "Bases":
        return "Sellers"
    if item_label == "Fechamento de bases":
        return "Fechamento de sellers"
    if item_label == "Fechamento Bases":
        return "Fechamento Seller"
    return item_label


def menu_for_role(
    role: int,
    ignorar_coleta: bool = False,
    modo_operacao: str = "codigo",
    tipo_owner: str = "subbase",
    entrada_obrigatoria: bool = False,
    conferencia_saida: bool = False,
):
    visible_sections = []
    tipo_owner = (tipo_owner or "subbase").strip().lower()
    if tipo_owner not in ("base", "subbase"):
        tipo_owner = "subbase"

    for section in MENU_DEFS:
        # Se o usuário pode ver a seção inteira
        if role in section["roles"]:
            # Filtra os itens permitidos (role + ignorar_coleta + modo_operacao + base_only)
            # coleta_only: ocultar sempre quando ignorar_coleta
            # visao360_only: sempre ocultar quando ignorar_coleta
            # entrada_only: mostrar só quando owner habilitou entrada obrigatória
            # conferencia_only: mostrar quando conferência de saída está habilitada (independe de sessões)
            # base_only: mostrar só quando tipo_owner == "base"; base_only_roles: aplicar só a esses roles (ex.: [1] = só admin exige base)
            allowed_items = []
            for item in section["items"]:
                if "roles" in item and role not in item["roles"]:
                    continue
                if item.get("base_only") and tipo_owner != "base":
                    roles_that_require_base = item.get("base_only_roles")
                    if roles_that_require_base is None or role in roles_that_require_base:
                        continue
                if item.get("entrada_only") and not entrada_obrigatoria:
                    continue
                if item.get("conferencia_only") and not conferencia_saida:
                    continue
                if ignorar_coleta and item.get("visao360_only"):
                    continue
                if ignorar_coleta and item.get("coleta_only"):
                    continue
                # Aplica label por tipo (Base -> Seller quando tipo_owner == "base")
                label = _menu_label_for_owner(item.get("label", ""), tipo_owner)
                allowed_items.append({**item, "label": label})

            if allowed_items:
                visible_sections.append({
                    "section": section["section"],
                    "icon": section["icon"],
                    "items": allowed_items
                })

    return visible_sections


# =============================
# ROUTER
# =============================

router = APIRouter(prefix="/ui", tags=["UI"])


@router.get("/menu")
def get_menu(user: User = Depends(get_current_user)):
    """
    Retorna o menu baseado no nível do usuário (role) e tipo do owner (base/subbase).
    Usa get_current_user diretamente, garantindo compatibilidade com /auth/me.
    """
    role = int(user.role)
    ignorar_coleta = bool(getattr(user, "ignorar_coleta", False))
    modo_operacao = getattr(user, "modo_operacao", None) or "codigo"
    tipo_owner = getattr(user, "tipo_owner", None) or "subbase"
    entrada_obrigatoria = bool(getattr(user, "entrada_obrigatoria_habilitada", False))
    conferencia_saida = bool(getattr(user, "conferencia_saida_habilitada", False))
    menu = menu_for_role(
        role,
        ignorar_coleta,
        modo_operacao,
        tipo_owner,
        entrada_obrigatoria=entrada_obrigatoria,
        conferencia_saida=conferencia_saida,
    )

    return {
        "role": role,
        "tipo_owner": tipo_owner,
        "menu": menu
    }
