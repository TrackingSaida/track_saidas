# =============================
# routes_ui.py  (VERSÃO AJUSTADA E FINAL)
# =============================

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from db import get_db
from auth import get_current_user
from models import Owner, User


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
                "hint": "Veja quem está em rota e o que precisa de cobrança",
            },
            {
                "label": "Coletas",
                "href": "tracking-coleta-leitura.html",
                "roles": [0, 1, 2, 3],
                "group": "scanner",
                "icon": "ri-inbox-archive-line",
                "coleta_only": True,
                "hint": "Registre coletas com bip ou leitura de código",
            },
            {
                "label": "Saídas",
                "href": "tracking-leitura.html",
                "roles": [0, 1, 2, 3],
                "group": "scanner",
                "icon": "ri-logout-box-r-line",
                "hint": "Registre saídas com bip ou leitura de código",
            },
            {
                "label": "Entrada",
                "href": "tracking-entrada-leitura.html",
                "roles": [0, 1, 2, 3],
                "group": "scanner",
                "icon": "ri-login-box-line",
                "entrada_only": True,
                "hint": "Registre a entrada dos pacotes na base",
            },
            {
                "label": "Pedidos",
                "href": "tracking-registros.html",
                "roles": [0, 1, 2, 3],
                "group": "consultas",
                "icon": "ri-file-list-3-line",
                "hint": "Liste e filtre pedidos, ocorrências e comprovantes",
            },
            {
                "label": "Coletas",
                "href": "tracking-coletas-operacao.html",
                "roles": [0, 1, 2, 3],
                "group": "consultas",
                "icon": "ri-truck-line",
                "coleta_only": True,
                "hint": "Consulte coletas e status da operação",
            },
            {
                "label": "Conferência de saída",
                "href": "tracking-conferencia-saida.html",
                "roles": [0, 1, 2, 3],
                "group": "consultas",
                "icon": "ri-checkbox-circle-line",
                "conferencia_only": True,
                "hint": "Confira volumes antes de liberar a distribuição",
            },
            {
                "label": "Avisos da base",
                "href": "tracking-avisos.html",
                "roles": [0, 1],
                "group": "consultas",
                "icon": "ri-megaphone-line",
                "hint": "Comunicados e avisos para a equipe da base",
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
                "hint": "Feche o período dos motoboys e confira valores",
            },
            {
                "label": "A pagar",
                "href": "tracking-entregadores-a-pagar.html",
                "roles": [0, 1],
                "group": "entregas",
                "icon": "ri-hand-coin-line",
                "hint": "Valores a pagar aos entregadores",
            },
            {
                "label": "Fechamento de bases",
                "href": "tracking-coletas-resumo.html",
                "roles": [0, 1],
                "coleta_only": True,
                "group": "coletas",
                "icon": "ri-building-2-line",
                "hint": "Feche o período das bases ou sellers",
            },
            {
                "label": "A receber",
                "href": "tracking-bases-a-receber.html",
                "roles": [0, 1],
                "coleta_only": True,
                "group": "coletas",
                "icon": "ri-wallet-3-line",
                "hint": "Valores a receber de bases ou sellers",
            },
            {
                "label": "Contabilidade",
                "href": "tracking-contabilidade.html",
                "roles": [0, 1],
                "icon": "ri-calculator-line",
                "hint": "Visão contábil e conciliação de valores",
            },
            {
                "label": "Cobrança de contas",
                "href": "tracking-cobranca-owners.html",
                "roles": [0],
                "icon": "ri-bill-line",
                "hint": "Cobrança e faturamento das contas ROTEVO",
            },
        ]
    },
    {
        "section": "Indicadores",
        "icon": "ri-dashboard-2-line",
        "roles": [0, 1, 2, 3],
        "items": [
            {
                "label": "Painel admin",
                "href": "dashboard-admin.html",
                "roles": [0],
                "icon": "ri-bar-chart-box-line",
                "hint": "Indicadores gerais da plataforma",
            },
            {
                "label": "Pesquisas",
                "href": "pesquisa-resultados.html",
                "roles": [0],
                "icon": "ri-survey-line",
                "hint": "Resultados das pesquisas de satisfação",
            },

            {
                "label": "Visão 360",
                "href": "dashboard-visao-360.html",
                "roles": [0, 1],
                "visao360_only": True,
                "icon": "ri-radar-line",
                "hint": "Visão consolidada da operação da conta",
            },
            {
                "label": "Coletas",
                "href": "dashboard-coletas.html",
                "roles": [0, 1],
                "coleta_only": True,
                "icon": "ri-pie-chart-2-line",
                "hint": "Indicadores de coletas",
            },
            {
                "label": "Saídas",
                "href": "dashboard-saidas.html",
                "roles": [0, 1],
                "icon": "ri-line-chart-line",
                "hint": "Indicadores de saídas e prazos",
            },
            {
                "label": "Financeiro",
                "href": "dashboard-financeiro.html",
                "roles": [0, 1],
                "icon": "ri-funds-line",
                "hint": "Indicadores financeiros",
            },
        ]
    },
    {
        "section": "Cadastros",
        "icon": "ri-user-settings-line",
        "roles": [0, 1],
        "items": [
            {
                "label": "Bases",
                "href": "tracking-base.html",
                "roles": [0, 1],
                "coleta_only": True,
                "icon": "ri-building-line",
                "hint": "Cadastro de bases ou sellers",
            },
            {
                "label": "Usuários",
                "href": "tracking-usuarios.html",
                "roles": [0, 1],
                "icon": "ri-team-line",
                "hint": "Usuários, perfis e acessos",
            },
            {
                "label": "Preços de entrega",
                "href": "tracking-valores-entrega.html",
                "roles": [0, 1],
                "icon": "ri-price-tag-3-line",
                "hint": "Tabelas e exceções de preço de entrega",
            },
            {
                "label": "Autenticação",
                "href": "tracking-autenticacao.html",
                "roles": [0, 1],
                "base_only": True,
                "base_only_roles": [1],
                "icon": "ri-shield-keyhole-line",
                "hint": "Integrações e tokens de canais",
            },
            {
                "label": "Central de Integrações",
                "href": "tracking-central-integracoes.html",
                "roles": [0],
                "icon": "ri-links-line",
                "hint": "Contas, distribuição e pendências",
            },
            {
                "label": "Aniversariantes",
                "href": "tracking-aniversariantes.html",
                "roles": [0, 1],
                "icon": "ri-cake-2-line",
                "hint": "Aniversariantes da equipe",
            },
        ]
    },
    {
        "section": "Configuração",
        "icon": "ri-settings-3-line",
        "roles": [0, 1],
        "items": [
            {
                "label": "Políticas gerais",
                "href": "tracking-politicas-gerais.html",
                "roles": [0, 1],
                "icon": "ri-file-text-line",
                "hint": "Regras gerais da operação",
            },
            {
                "label": "Comprovante de entrega",
                "href": "tracking-campos-obrigatorios-servico.html",
                "roles": [0, 1],
                "icon": "ri-image-line",
                "hint": "Campos obrigatórios do comprovante por serviço",
            },
            {
                "label": "Campos do avulso",
                "href": "tracking-campos-avulso.html",
                "roles": [0, 1],
                "icon": "ri-input-field",
                "hint": "Campos extras para envios avulsos",
            },
            {
                "label": "Guia do usuário",
                "href": "tracking-guia-usuario.html",
                "roles": [0, 1],
                "icon": "ri-book-open-line",
                "hint": "Documentação e tutoriais do ROTEVO",
            },
            {
                "label": "Contas",
                "href": "admin-owners.html",
                "roles": [0],
                "icon": "ri-bank-card-line",
                "hint": "Administração das contas da plataforma",
            },
        ]
    },
]


# =============================
# FUNÇÃO QUE MONTA MENU FINAL
# =============================

def _menu_label_for_owner(item_label: str, tipo_owner: str, clientes_modo: str = "bases") -> str:
    """Troca labels conforme o modo de clientes da operação."""
    modo = (clientes_modo or "").strip().lower()
    if (tipo_owner or "").strip().lower() == "base":
        modo = "sellers"
    if modo == "sellers":
        if item_label == "Bases":
            return "Sellers"
        if item_label == "Fechamento de bases":
            return "Fechamento de sellers"
        if item_label == "Fechamento Bases":
            return "Fechamento Seller"
        return item_label
    if modo == "ambos":
        if item_label == "Bases":
            return "Clientes"
        if item_label == "Fechamento de bases":
            return "Fechamento de clientes"
        if item_label == "Fechamento Bases":
            return "Fechamento Cliente"
        return item_label
    return item_label


def menu_for_role(
    role: int,
    ignorar_coleta: bool = False,
    modo_operacao: str = "codigo",
    tipo_owner: str = "subbase",
    entrada_obrigatoria: bool = False,
    conferencia_saida: bool = False,
    clientes_modo: str = "bases",
):
    visible_sections = []
    tipo_owner = (tipo_owner or "subbase").strip().lower()
    if tipo_owner not in ("base", "subbase"):
        tipo_owner = "subbase"
    from clientes_modo import normalizar_clientes_modo

    clientes_modo = normalizar_clientes_modo(clientes_modo, tipo_owner=tipo_owner)
    trabalha_sellers = clientes_modo in ("sellers", "ambos")

    for section in MENU_DEFS:
        if role in section["roles"]:
            allowed_items = []
            for item in section["items"]:
                if "roles" in item and role not in item["roles"]:
                    continue
                if item.get("base_only") and not trabalha_sellers:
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
                label = _menu_label_for_owner(item.get("label", ""), tipo_owner, clientes_modo)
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
def get_menu(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """
    Retorna o menu baseado no nível do usuário (role) e tipo do owner (base/subbase).
    Usa get_current_user diretamente, garantindo compatibilidade com /auth/me.
    """
    role = int(user.role)
    ignorar_coleta = bool(getattr(user, "ignorar_coleta", False))
    modo_operacao = getattr(user, "modo_operacao", None) or "codigo"
    tipo_owner = getattr(user, "tipo_owner", None) or "subbase"
    clientes_modo = getattr(user, "clientes_modo", None) or "bases"
    sub_base = (getattr(user, "sub_base", None) or "").strip()
    if sub_base:
        owner = db.scalar(select(Owner).where(Owner.sub_base == sub_base))
        if owner is not None:
            from clientes_modo import clientes_modo_do_owner

            tipo_owner = "base" if (getattr(owner, "tipo_owner", None) or "").strip().lower() == "base" else "subbase"
            clientes_modo = clientes_modo_do_owner(owner)
    entrada_obrigatoria = bool(getattr(user, "entrada_obrigatoria_habilitada", False))
    conferencia_saida = bool(getattr(user, "conferencia_saida_habilitada", False))
    menu = menu_for_role(
        role,
        ignorar_coleta,
        modo_operacao,
        tipo_owner,
        entrada_obrigatoria=entrada_obrigatoria,
        conferencia_saida=conferencia_saida,
        clientes_modo=clientes_modo,
    )

    return {
        "role": role,
        "tipo_owner": tipo_owner,
        "clientes_modo": clientes_modo,
        "menu": menu
    }
