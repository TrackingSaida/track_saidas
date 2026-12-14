"""Catálogo versionado da campanha de pesquisas ROTEVO (PRD-021).

Fonte única das perguntas, textos, vigência e validação de payload.
Alterar pesquisa = alterar este arquivo + bump de versao.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Optional

CAMPANHA_CODIGO = "rotevo-satisfacao-2026"
QUESTIONARIO_VERSAO = "1.1.0"

# Vigência da campanha (UTC naive, alinhado às colunas TIMESTAMP sem tz).
CAMPANHA_INICIO = datetime(2026, 11, 29, 0, 0, 0)
CAMPANHA_FIM = datetime(2027, 6, 30, 23, 59, 59)
CAMPANHA_ATIVA = True

TEMPO_ESTIMADO_MIN = 5
ENVIOS_POR_HORA_POR_IP = 8

PERFIS = frozenset({"admin", "motoboy"})

TEXTOS = {
    "admin": {
        "titulo": "Pesquisa ROTEVO — Administradores",
        "subtitulo": "Ajude a decidir o que evoluir no ROTEVO.",
        "privacidade": (
            "Não pedimos seu nome. As respostas ficam com o time do ROTEVO. "
            "Se você deixar um contato no final, ele serve só para convite de teste. "
            "Guardamos o IP por um prazo curto para limitar abusos. "
            "O que você escrever pode identificar você."
        ),
        "aceite": "Entendi como minhas respostas serão usadas.",
        "obrigado": "Recebemos sua resposta. Ela ajuda a decidir o que melhorar no ROTEVO.",
        "encerrada": "Esta pesquisa encerrou. Obrigado pelo interesse.",
    },
    "motoboy": {
        "titulo": "Pesquisa ROTEVO — Entregadores",
        "subtitulo": "Sua opinião melhora o aplicativo.",
        "privacidade": (
            "Sua base não vê esta resposta. Não pedimos seu nome. "
            "O time do ROTEVO usa as respostas para melhorar o aplicativo. "
            "Guardamos o IP por um prazo curto para limitar abusos."
        ),
        "aceite": "Entendi como minhas respostas serão usadas.",
        "obrigado": "Valeu. Sua resposta chegou. Sua base não vê o que você escreveu.",
        "encerrada": "Esta pesquisa encerrou. Valeu pelo interesse.",
    },
}


def _opt(oid: str, label: str, **extra: Any) -> dict[str, Any]:
    item = {"id": oid, "label": label}
    item.update(extra)
    return item


def _pergunta(
    pid: str,
    tipo: str,
    enunciado: str,
    *,
    obrigatoria: bool = True,
    opcoes: Optional[list[dict[str, Any]]] = None,
    max_selecoes: Optional[int] = None,
    max_chars: Optional[int] = None,
    quando: Optional[dict[str, Any]] = None,
    enunciados_nps: Optional[dict[str, str]] = None,
    placeholder: Optional[str] = None,
    ajuda: Optional[str] = None,
) -> dict[str, Any]:
    q: dict[str, Any] = {
        "id": pid,
        "tipo": tipo,
        "enunciado": enunciado,
        "obrigatoria": obrigatoria,
    }
    if opcoes is not None:
        q["opcoes"] = opcoes
    if max_selecoes is not None:
        q["max_selecoes"] = max_selecoes
    if max_chars is not None:
        q["max_chars"] = max_chars
    if quando is not None:
        q["quando"] = quando
    if enunciados_nps is not None:
        q["enunciados_nps"] = enunciados_nps
    if placeholder is not None:
        q["placeholder"] = placeholder
    if ajuda is not None:
        q["ajuda"] = ajuda
    return q


QUESTIONARIO_ADMIN: dict[str, Any] = {
    "perfil": "admin",
    "passos": [
        {
            "id": "sobre",
            "titulo": "Sobre você",
            "perguntas": [
                _pergunta(
                    "A1",
                    "unica",
                    "Como você usa o ROTEVO hoje?",
                    opcoes=[
                        _opt("cuido_operacao", "Cuido da operação"),
                        _opt("cuido_e_opero", "Cuido da operação e também opero no dia a dia"),
                        _opt("opero_somente", "Opero no dia a dia e não administro"),
                        _opt("uso_pouco", "Uso pouco ou estou começando"),
                    ],
                ),
            ],
        },
        {
            "id": "nota",
            "titulo": "Nota",
            "perguntas": [
                _pergunta(
                    "A2",
                    "nps",
                    "De 0 a 10, o quanto você recomendaria o ROTEVO para outra operação de entregas?",
                ),
                _pergunta(
                    "A3",
                    "texto",
                    "Se quiser, conte em uma frase o motivo da nota.",
                    obrigatoria=False,
                    max_chars=400,
                    placeholder="Uma frase já ajuda",
                ),
            ],
        },
        {
            "id": "experiencia",
            "titulo": "Experiência",
            "perguntas": [
                _pergunta(
                    "A4",
                    "unica",
                    "No geral, como você se sente com o ROTEVO?",
                    opcoes=[
                        _opt("muito_satisfeito", "Muito satisfeito"),
                        _opt("satisfeito", "Satisfeito"),
                        _opt("neutro", "Nem satisfeito nem insatisfeito"),
                        _opt("insatisfeito", "Insatisfeito"),
                        _opt("muito_insatisfeito", "Muito insatisfeito"),
                    ],
                ),
                _pergunta(
                    "A5",
                    "unica",
                    "Usar o ROTEVO no dia a dia é:",
                    opcoes=[
                        _opt("muito_facil", "Muito fácil"),
                        _opt("facil", "Fácil"),
                        _opt("neutro", "Nem fácil nem difícil"),
                        _opt("dificil", "Difícil"),
                        _opt("muito_dificil", "Muito difícil"),
                    ],
                ),
            ],
        },
        {
            "id": "explica_nota",
            "titulo": "O que explica a nota",
            "perguntas": [
                _pergunta(
                    "A6",
                    "multipla",
                    "Escolha até 2.",
                    max_selecoes=2,
                    enunciados_nps={
                        "promotor": "O que mais sustenta essa nota?",
                        "neutro": "O que falta para você recomendar sem ressalva?",
                        "detrator": "O que mais derruba essa nota?",
                    },
                    opcoes=[
                        _opt("facilidade", "Facilidade de uso"),
                        _opt("desempenho", "Desempenho e estabilidade"),
                        _opt("confianca", "Confiança nas informações"),
                        _opt("suporte", "Suporte"),
                        _opt("custo_beneficio", "Custo-benefício"),
                        _opt("gestao", "Ajuda na gestão da operação"),
                        _opt("nenhuma", "Nenhuma dessas", exclusiva=True),
                    ],
                ),
            ],
        },
        {
            "id": "dificuldades",
            "titulo": "Dificuldades",
            "perguntas": [
                _pergunta(
                    "A7",
                    "multipla",
                    "O que toma mais tempo ou mais atrapalha hoje? Escolha até 3.",
                    max_selecoes=3,
                    opcoes=[
                        _opt("coletas", "Coletas"),
                        _opt("entradas", "Entradas"),
                        _opt("saidas_conferencia", "Saídas e conferência"),
                        _opt("acompanhar", "Acompanhar pedidos"),
                        _opt("entregadores", "Entregadores"),
                        _opt("comprovante", "Comprovante de entrega"),
                        _opt("fechamento", "Fechamento"),
                        _opt("financeiro", "Financeiro"),
                        _opt("relatorios", "Relatórios"),
                        _opt("sellers", "Sellers"),
                        _opt("etiquetas", "Etiquetas"),
                        _opt("achar_info", "Achar uma informação"),
                        _opt("nenhuma", "Nenhuma me atrapalha", exclusiva=True),
                        _opt("outra", "Outra", abre_texto=True),
                    ],
                ),
                _pergunta(
                    "A8",
                    "unica",
                    "Com que frequência isso acontece?",
                    quando={"pergunta": "A7", "nao_contem": "nenhuma"},
                    opcoes=[
                        _opt("quase_todo_dia", "Quase todo dia"),
                        _opt("algumas_semana", "Algumas vezes por semana"),
                        _opt("de_vez_em_quando", "De vez em quando"),
                        _opt("raramente", "Raramente"),
                    ],
                ),
            ],
        },
        {
            "id": "fora",
            "titulo": "Fora do ROTEVO",
            "perguntas": [
                _pergunta(
                    "A9",
                    "multipla",
                    "O que a operação ainda faz fora do ROTEVO?",
                    max_selecoes=5,
                    opcoes=[
                        _opt("planilha", "Planilha"),
                        _opt("whatsapp", "WhatsApp"),
                        _opt("outro_sistema", "Outro sistema de gestão"),
                        _opt("papel", "Papel ou caderno"),
                        _opt("nada", "Nada disso, fica no ROTEVO", exclusiva=True),
                        _opt("outra", "Outra", abre_texto=True),
                    ],
                ),
                _pergunta(
                    "A18",
                    "unica",
                    "Já usou outro sistema de gestão de entregas (além do ROTEVO)?",
                    ajuda=(
                        "Não considere Shopee, Mercado Livre/Flex nem apps usados "
                        "só para dar baixa na plataforma."
                    ),
                    opcoes=[
                        _opt("sim", "Sim"),
                        _opt("nao", "Não"),
                        _opt("prefiro_nao", "Prefiro não dizer"),
                    ],
                ),
                _pergunta(
                    "A19",
                    "multipla",
                    "O que te fez parar (ou quase parar) de usar esse outro sistema? Escolha até 3.",
                    max_selecoes=3,
                    quando={"pergunta": "A18", "igual": "sim"},
                    opcoes=[
                        _opt("complicado", "Era complicado de usar"),
                        _opt("instavel", "Travava ou falhava"),
                        _opt("caro", "Ficou caro"),
                        _opt("suporte_fraco", "Suporte fraco"),
                        _opt("faltava_gestao", "Faltava gestão da operação"),
                        _opt("faltava_entregador", "App do entregador fraco"),
                        _opt("integracao", "Integração fraca com marketplaces"),
                        _opt("confianca", "Não confiei nas informações"),
                        _opt("mudou_operacao", "A operação mudou e não cabia mais"),
                        _opt("nenhuma", "Nenhuma dessas", exclusiva=True),
                        _opt("outra", "Outra", abre_texto=True),
                    ],
                ),
                _pergunta(
                    "A20",
                    "multipla",
                    "O que você gostava ou sentia falta nesse outro sistema? Escolha até 3.",
                    max_selecoes=3,
                    quando={"pergunta": "A18", "igual": "sim"},
                    opcoes=[
                        _opt("simplicidade", "Simplicidade"),
                        _opt("velocidade", "Velocidade no dia a dia"),
                        _opt("relatorios", "Relatórios"),
                        _opt("financeiro", "Financeiro e cobrança"),
                        _opt("roteirizacao", "Roteirização"),
                        _opt("app_entregador", "App do entregador"),
                        _opt("integracoes", "Integrações"),
                        _opt("suporte", "Suporte"),
                        _opt("preco", "Preço"),
                        _opt("nenhuma", "Nada em especial", exclusiva=True),
                        _opt("outra", "Outra", abre_texto=True),
                    ],
                ),
            ],
        },
        {
            "id": "onde_opera",
            "titulo": "Onde você opera",
            "perguntas": [
                _pergunta(
                    "A21",
                    "unica",
                    "Para cadastros e configurações, você prefere:",
                    opcoes=[
                        _opt("web", "Preferencialmente no computador (web)"),
                        _opt("app", "Preferencialmente no celular (app)"),
                        _opt("ambos", "Tanto faz / uso os dois"),
                        _opt("quase_nao", "Quase não faço isso"),
                    ],
                ),
            ],
        },
        {
            "id": "evoluir",
            "titulo": "O que evoluir",
            "perguntas": [
                _pergunta(
                    "A10",
                    "multipla",
                    "Se o ROTEVO pudesse evoluir em apenas 3 pontos, quais você escolheria?",
                    max_selecoes=3,
                    opcoes=[
                        _opt("ios", "Aplicativo para iPhone", tag="nova"),
                        _opt("assistente_wa", "Assistente no WhatsApp para consultar pedido", tag="nova"),
                        _opt("rastreio_publico", "Página para o cliente acompanhar o pedido", tag="nova"),
                        _opt("entregador_tempo_real", "Ver onde o entregador está em tempo real", tag="nova"),
                        _opt("pacote_na_base", "Achar o pacote dentro da base", tag="nova"),
                        _opt("roteirizacao", "Roteirização e distribuição melhores", tag="melhoria"),
                        _opt("alerta_atraso", "Aviso de pedido atrasado ou parado", tag="melhoria"),
                        _opt("integracoes", "Integrações além de Mercado Livre e Shopee", tag="melhoria"),
                        _opt("relatorios_custom", "Relatórios do meu jeito", tag="melhoria"),
                        _opt(
                            "fechamento_auto",
                            "Gerar fechamento e cobrança de forma mais automática",
                            tag="melhoria",
                        ),
                        _opt("devolucao", "Devolução e ocorrência mais simples", tag="melhoria"),
                        _opt("portal_seller", "Portal do seller melhor", tag="melhoria"),
                        _opt("etiqueta", "Etiqueta mais simples de imprimir", tag="melhoria"),
                        _opt("offline", "Continuar operando sem internet", tag="melhoria"),
                    ],
                ),
            ],
        },
        {
            "id": "whatsapp_fechamento",
            "titulo": "Assistente e fechamento",
            "perguntas": [
                _pergunta(
                    "A11",
                    "unica",
                    "Hoje pedem no WhatsApp se o pedido foi entregue, quem levou ou se tem comprovante?",
                    opcoes=[
                        _opt("varias_dia", "Várias vezes por dia"),
                        _opt("algumas_semana", "Algumas vezes por semana"),
                        _opt("poucas", "Poucas vezes"),
                        _opt("quase_nunca", "Quase nunca"),
                    ],
                ),
                _pergunta(
                    "A12",
                    "unica",
                    "Quanto tempo isso toma de quem responde?",
                    quando={"pergunta": "A11", "nao_igual": "quase_nunca"},
                    opcoes=[
                        _opt("menos_15", "Menos de 15 minutos por dia"),
                        _opt("15_60", "De 15 a 60 minutos"),
                        _opt("mais_1h", "Mais de 1 hora"),
                        _opt("nao_sei", "Não sei"),
                    ],
                ),
                _pergunta(
                    "A13",
                    "multipla",
                    "Quem mais precisaria consultar? Escolha até 3.",
                    max_selecoes=3,
                    quando={"pergunta": "A11", "nao_igual": "quase_nunca"},
                    opcoes=[
                        _opt("administracao", "Administração"),
                        _opt("opera_base", "Quem opera a base"),
                        _opt("entregador", "Entregador"),
                        _opt("seller", "Seller ou cliente da base"),
                        _opt("destinatario", "Destinatário"),
                        _opt("outra", "Outra", abre_texto=True),
                    ],
                ),
                _pergunta(
                    "A14",
                    "multipla",
                    "O que essa consulta precisaria responder? Escolha até 3.",
                    max_selecoes=3,
                    quando={"pergunta": "A11", "nao_igual": "quase_nunca"},
                    opcoes=[
                        _opt("entregue", "Já foi entregue?"),
                        _opt("status", "Qual é o status agora?"),
                        _opt("quando", "Quando foi entregue?"),
                        _opt("entregador", "Qual entregador está com o pedido?"),
                        _opt("motivo", "Por que não foi entregue?"),
                        _opt("comprovante", "Tem comprovante?"),
                        _opt("outra", "Outra", abre_texto=True),
                    ],
                ),
                _pergunta(
                    "A15",
                    "texto",
                    "Tem alguma melhoria, ou algo de outro sistema, que você queira ver no ROTEVO?",
                    obrigatoria=False,
                    max_chars=400,
                ),
                _pergunta(
                    "A16",
                    "unica",
                    "Quer participar de testes de novidades?",
                    opcoes=[
                        _opt("sim", "Sim"),
                        _opt("agora_nao", "Agora não"),
                    ],
                ),
                _pergunta(
                    "A17",
                    "whatsapp",
                    "WhatsApp para o convite.",
                    obrigatoria=False,
                    quando={"pergunta": "A16", "igual": "sim"},
                    ajuda="Só usamos para chamar você para um teste.",
                    max_chars=11,
                ),
            ],
        },
    ],
}


QUESTIONARIO_MOTOBOY: dict[str, Any] = {
    "perfil": "motoboy",
    "passos": [
        {
            "id": "celular",
            "titulo": "Seu celular",
            "perguntas": [
                _pergunta(
                    "M1",
                    "unica",
                    "Seu celular é:",
                    opcoes=[
                        _opt("android", "Android"),
                        _opt("iphone", "iPhone"),
                        _opt("nao_sei", "Não sei"),
                    ],
                ),
                _pergunta(
                    "M2",
                    "unica",
                    "Você usa o aplicativo do ROTEVO:",
                    opcoes=[
                        _opt("todo_dia", "Todo dia"),
                        _opt("alguns_dias", "Alguns dias"),
                        _opt("quase_nao", "Quase não uso"),
                    ],
                ),
                _pergunta(
                    "M3",
                    "unica",
                    "O que mais te impede?",
                    quando={"pergunta": "M2", "igual": "quase_nao"},
                    opcoes=[
                        _opt(
                            "iphone",
                            "Meu celular é iPhone",
                            quando_opcao={"pergunta": "M1", "em": ["iphone", "nao_sei"]},
                        ),
                        _opt("base_nao_pede", "A base não pede para usar"),
                        _opt("dificil", "Acho difícil"),
                        _opt("outro_jeito", "Prefiro outro jeito"),
                        _opt("outro", "Outro", abre_texto=True),
                    ],
                ),
            ],
        },
        {
            "id": "nota",
            "titulo": "Nota",
            "perguntas": [
                _pergunta(
                    "M4",
                    "nps",
                    "De 0 a 10, você indicaria o aplicativo do ROTEVO para outro entregador?",
                ),
                _pergunta(
                    "M5",
                    "texto",
                    "Por que você deu essa nota?",
                    obrigatoria=False,
                    max_chars=400,
                    placeholder="Uma frase já ajuda",
                ),
            ],
        },
        {
            "id": "dia_a_dia",
            "titulo": "No dia a dia",
            "perguntas": [
                _pergunta(
                    "M6",
                    "multipla",
                    "O que você mais usa no aplicativo? Escolha até 3.",
                    max_selecoes=3,
                    quando={"pergunta": "M2", "nao_igual": "quase_nao"},
                    opcoes=[
                        _opt("ver_entregas", "Ver as entregas"),
                        _opt("ler_codigo", "Ler o código"),
                        _opt("seguir_rota", "Seguir a rota"),
                        _opt("foto_comprovante", "Tirar a foto do comprovante"),
                        _opt("finalizar", "Finalizar a entrega"),
                        _opt("ganhos", "Ver quanto vou receber"),
                        _opt("falar_base", "Falar com a base"),
                    ],
                ),
                _pergunta(
                    "M7",
                    "unica",
                    "O aplicativo é fácil de usar?",
                    opcoes=[
                        _opt("muito_facil", "Muito fácil"),
                        _opt("facil", "Fácil"),
                        _opt("mais_ou_menos", "Mais ou menos"),
                        _opt("dificil", "Difícil"),
                        _opt("muito_dificil", "Muito difícil"),
                    ],
                ),
                _pergunta(
                    "M8",
                    "unica",
                    "Ele ajuda você a entregar mais rápido?",
                    opcoes=[
                        _opt("ajuda_muito", "Ajuda muito"),
                        _opt("ajuda", "Ajuda"),
                        _opt("tanto_faz", "Tanto faz"),
                        _opt("atrapalha", "Atrapalha"),
                    ],
                ),
            ],
        },
        {
            "id": "atrapalha",
            "titulo": "O que atrapalha",
            "perguntas": [
                _pergunta(
                    "M9",
                    "multipla",
                    "O que mais te atrapalha na entrega? Escolha até 3.",
                    max_selecoes=3,
                    opcoes=[
                        _opt("lento", "App lento ou travando"),
                        _opt("ler_codigo", "Ler o código"),
                        _opt("camera", "Câmera"),
                        _opt("foto_comprovante", "Tirar a foto do comprovante"),
                        _opt("bateria", "Gasta muita bateria"),
                        _opt("internet_gasto", "Gasta muita internet"),
                        _opt("sem_internet", "Fica sem internet"),
                        _opt("endereco", "Endereço errado"),
                        _opt("achar_pessoa", "Achar a pessoa"),
                        _opt("pacote_bag", "Achar o pacote na bag"),
                        _opt("muitos_toques", "Muitos toques para finalizar"),
                        _opt("rota", "A rota não ajuda"),
                        _opt("ganhos", "Ver quanto vou receber"),
                        _opt("falar_base", "Falar com a base"),
                        _opt("nada", "Nada disso", exclusiva=True),
                        _opt("outra", "Outra", abre_texto=True),
                    ],
                ),
            ],
        },
        {
            "id": "outros_apps",
            "titulo": "Outros aplicativos",
            "perguntas": [
                _pergunta(
                    "M10",
                    "multipla",
                    "Durante a entrega, você precisa abrir outro aplicativo?",
                    max_selecoes=5,
                    opcoes=[
                        _opt("nao", "Não", exclusiva=True),
                        _opt("whatsapp", "WhatsApp"),
                        _opt("mapa", "Mapa, como Google ou Waze"),
                        _opt(
                            "baixa_plataforma",
                            "App da Shopee ou do Mercado Livre (só para dar baixa)",
                        ),
                        _opt("planilha", "Planilha ou anotação"),
                        _opt("outro_app", "Outro app de gestão / transportadora"),
                        _opt("outro", "Outro", abre_texto=True),
                    ],
                ),
            ],
        },
        {
            "id": "ajudaria",
            "titulo": "O que ajudaria",
            "perguntas": [
                _pergunta(
                    "M11",
                    "multipla",
                    "O que mais ajudaria o seu dia? Escolha até 3.",
                    max_selecoes=3,
                    opcoes=[
                        _opt("ios", "Aplicativo no iPhone", tag="nova"),
                        _opt("wa_cliente", "Chamar o cliente no WhatsApp", tag="nova"),
                        _opt("msg_pronta", "Mensagem pronta para o cliente", tag="nova"),
                        _opt("meta", "Meta de entregas", tag="nova"),
                        _opt("combustivel", "Anotar combustível e quilometragem", tag="nova"),
                        _opt("pacote_bag", "Achar o pacote na bag", tag="nova"),
                        _opt("offline", "Funcionar sem internet", tag="melhoria"),
                        _opt("rota", "Rota mais esperta", tag="melhoria"),
                        _opt("mapa", "Mapa com todas as entregas que faltam", tag="melhoria"),
                        _opt("finalizar", "Finalizar em menos toques", tag="melhoria"),
                        _opt("ler_codigo", "Ler o código mais rápido", tag="melhoria"),
                        _opt("ganhos", "Ver o ganho do dia, da semana e do mês", tag="melhoria"),
                        _opt("aviso", "Aviso do que ainda falta entregar", tag="melhoria"),
                        _opt("falar_base", "Falar com a base pelo aplicativo", tag="melhoria"),
                    ],
                ),
            ],
        },
        {
            "id": "fechamento",
            "titulo": "Fechamento",
            "perguntas": [
                _pergunta(
                    "M12",
                    "texto",
                    "Tem alguma coisa que você queria no aplicativo e não apareceu aqui?",
                    obrigatoria=False,
                    max_chars=400,
                ),
                _pergunta(
                    "M13",
                    "unica",
                    "Quer testar novidade do aplicativo antes dos outros?",
                    opcoes=[
                        _opt("quero", "Quero"),
                        _opt("agora_nao", "Agora não"),
                    ],
                ),
                _pergunta(
                    "M14",
                    "whatsapp",
                    "WhatsApp para o convite.",
                    obrigatoria=False,
                    quando={"pergunta": "M13", "igual": "quero"},
                    ajuda="Só usamos para chamar você para um teste.",
                    max_chars=11,
                ),
            ],
        },
    ],
}


def _now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def campanha_aberta(agora: Optional[datetime] = None) -> bool:
    agora = agora or _now_naive()
    if not CAMPANHA_ATIVA:
        return False
    return CAMPANHA_INICIO <= agora <= CAMPANHA_FIM


def nps_faixa(nota: int) -> str:
    if nota >= 9:
        return "promotor"
    if nota >= 7:
        return "neutro"
    return "detrator"


def calcular_nps(notas: list[int]) -> dict[str, Any]:
    """Metodologia oficial. Retorna None se não houver notas."""
    validas = [n for n in notas if isinstance(n, int) and 0 <= n <= 10]
    total = len(validas)
    if total == 0:
        return {
            "nps": None,
            "total": 0,
            "promotores": 0,
            "neutros": 0,
            "detratores": 0,
            "pct_promotores": 0.0,
            "pct_neutros": 0.0,
            "pct_detratores": 0.0,
            "distribuicao": {str(i): 0 for i in range(11)},
        }
    prom = sum(1 for n in validas if n >= 9)
    neu = sum(1 for n in validas if 7 <= n <= 8)
    det = sum(1 for n in validas if n <= 6)
    dist = {str(i): sum(1 for n in validas if n == i) for i in range(11)}
    pct_p = (prom / total) * 100.0
    pct_d = (det / total) * 100.0
    return {
        "nps": round(pct_p - pct_d, 1),
        "total": total,
        "promotores": prom,
        "neutros": neu,
        "detratores": det,
        "pct_promotores": round(pct_p, 1),
        "pct_neutros": round((neu / total) * 100.0, 1),
        "pct_detratores": round(pct_d, 1),
        "distribuicao": dist,
    }


def questionario_para(perfil: str) -> dict[str, Any]:
    if perfil == "admin":
        return QUESTIONARIO_ADMIN
    if perfil == "motoboy":
        return QUESTIONARIO_MOTOBOY
    raise KeyError(perfil)


def _index_perguntas(perfil: str) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for passo in questionario_para(perfil)["passos"]:
        for q in passo["perguntas"]:
            out[q["id"]] = q
    return out


def _condicao_ok(quando: Optional[dict[str, Any]], respostas: dict[str, Any]) -> bool:
    if not quando:
        return True
    pid = quando.get("pergunta")
    valor = respostas.get(pid)
    if "igual" in quando:
        if isinstance(valor, dict):
            return valor.get("id") == quando["igual"]
        return valor == quando["igual"]
    if "nao_igual" in quando:
        if isinstance(valor, dict):
            return valor.get("id") != quando["nao_igual"]
        return valor != quando["nao_igual"]
    if "nao_contem" in quando:
        ids = _ids_selecionados(valor)
        return quando["nao_contem"] not in ids
    return True


def _ids_selecionados(valor: Any) -> list[str]:
    if valor is None:
        return []
    if isinstance(valor, list):
        out = []
        for item in valor:
            if isinstance(item, dict):
                out.append(str(item.get("id") or ""))
            else:
                out.append(str(item))
        return [x for x in out if x]
    if isinstance(valor, dict):
        oid = valor.get("id")
        return [str(oid)] if oid else []
    return [str(valor)]


def _somente_digitos(s: str) -> str:
    return re.sub(r"\D+", "", s or "")


def validar_respostas(perfil: str, respostas: dict[str, Any]) -> tuple[dict[str, Any], Optional[str]]:
    """Valida e normaliza. Retorna (payload_limpo, erro)."""
    if not isinstance(respostas, dict):
        return {}, "Formato de respostas inválido."

    catalogo = _index_perguntas(perfil)
    limpo: dict[str, Any] = {}

    # Primeira passagem: só perguntas sem dependência circular — avalia na ordem do catálogo
    for pid, q in catalogo.items():
        # Condições usam o que já foi normalizado + o restante bruto.
        respostas_ctx = {**respostas, **limpo}
        if not _condicao_ok(q.get("quando"), respostas_ctx):
            continue

        raw = respostas.get(pid)
        tipo = q["tipo"]
        obrigatoria = bool(q.get("obrigatoria", True))

        if tipo == "nps":
            if raw is None or raw == "":
                if obrigatoria:
                    return {}, f"Responda a pergunta {pid}."
                continue
            try:
                nota = int(raw)
            except (TypeError, ValueError):
                return {}, f"Nota inválida em {pid}."
            if nota < 0 or nota > 10:
                return {}, f"Nota inválida em {pid}."
            limpo[pid] = nota
            limpo[f"{pid}_faixa"] = nps_faixa(nota)
            continue

        if tipo == "texto":
            texto = "" if raw is None else str(raw).strip()
            max_chars = int(q.get("max_chars") or 400)
            if len(texto) > max_chars:
                return {}, f"Texto longo demais em {pid}."
            if obrigatoria and not texto:
                return {}, f"Responda a pergunta {pid}."
            if texto:
                limpo[pid] = texto
            continue

        if tipo == "whatsapp":
            digits = _somente_digitos("" if raw is None else str(raw))
            if not digits:
                if obrigatoria:
                    return {}, f"Informe o WhatsApp em {pid}."
                continue
            if len(digits) not in (10, 11):
                return {}, "WhatsApp precisa ter 10 ou 11 dígitos."
            limpo[pid] = digits
            continue

        if tipo == "unica":
            opcoes = {o["id"]: o for o in q.get("opcoes") or []}
            # filtrar opções condicionais
            opcoes_visiveis = {
                oid: o
                for oid, o in opcoes.items()
                if _opcao_visivel(o, respostas_ctx)
            }
            escolhido = None
            if isinstance(raw, dict):
                escolhido = raw.get("id")
            elif isinstance(raw, str):
                escolhido = raw
            if not escolhido:
                if obrigatoria:
                    return {}, f"Responda a pergunta {pid}."
                continue
            if escolhido not in opcoes_visiveis:
                return {}, f"Opção inválida em {pid}."
            item: dict[str, Any] = {"id": escolhido}
            if opcoes_visiveis[escolhido].get("abre_texto"):
                txt = ""
                if isinstance(raw, dict):
                    txt = str(raw.get("texto") or "").strip()
                if not txt:
                    return {}, f"Descreva a opção Outra em {pid}."
                if len(txt) > 160:
                    return {}, f"Texto longo demais em {pid}."
                item["texto"] = txt
            limpo[pid] = item
            continue

        if tipo == "multipla":
            opcoes = {o["id"]: o for o in q.get("opcoes") or []}
            opcoes_visiveis = {
                oid: o
                for oid, o in opcoes.items()
                if _opcao_visivel(o, respostas_ctx)
            }
            raw_list = raw if isinstance(raw, list) else ([] if raw is None else [raw])
            selecionados: list[dict[str, Any]] = []
            ids_sel: list[str] = []
            for item_raw in raw_list:
                if isinstance(item_raw, dict):
                    oid = item_raw.get("id")
                    txt = str(item_raw.get("texto") or "").strip()
                else:
                    oid = item_raw
                    txt = ""
                if not oid:
                    continue
                oid = str(oid)
                if oid not in opcoes_visiveis:
                    return {}, f"Opção inválida em {pid}."
                if oid in ids_sel:
                    continue
                entry: dict[str, Any] = {"id": oid}
                if opcoes_visiveis[oid].get("abre_texto"):
                    if not txt:
                        return {}, f"Descreva a opção Outra em {pid}."
                    if len(txt) > 160:
                        return {}, f"Texto longo demais em {pid}."
                    entry["texto"] = txt
                selecionados.append(entry)
                ids_sel.append(oid)

            if not selecionados:
                if obrigatoria:
                    return {}, f"Responda a pergunta {pid}."
                continue

            exclusivas = [o["id"] for o in opcoes_visiveis.values() if o.get("exclusiva")]
            tem_excl = [i for i in ids_sel if i in exclusivas]
            if tem_excl and len(ids_sel) > 1:
                return {}, f"A opção exclusiva não pode ser combinada em {pid}."

            max_sel = int(q.get("max_selecoes") or 99)
            if len(ids_sel) > max_sel:
                return {}, f"Escolha no máximo {max_sel} opções em {pid}."

            limpo[pid] = selecionados
            continue

        return {}, f"Tipo de pergunta não suportado: {tipo}."

    # A6 precisa da faixa do NPS
    if perfil == "admin" and "A2" in limpo and "A6" in limpo:
        limpo["A6_faixa"] = limpo.get("A2_faixa")

    return limpo, None


def _opcao_visivel(opcao: dict[str, Any], respostas: dict[str, Any]) -> bool:
    quando = opcao.get("quando_opcao")
    if not quando:
        return True
    pid = quando.get("pergunta")
    valor = respostas.get(pid)
    ids = _ids_selecionados(valor)
    if "em" in quando:
        return any(i in quando["em"] for i in ids) or (
            isinstance(valor, dict) and valor.get("id") in quando["em"]
        ) or (isinstance(valor, str) and valor in quando["em"])
    return True


def payload_publico(perfil: str) -> dict[str, Any]:
    aberta = campanha_aberta()
    return {
        "status": "aberta" if aberta else "encerrada",
        "campanha": {
            "codigo": CAMPANHA_CODIGO,
            "versao": QUESTIONARIO_VERSAO,
            "perfil": perfil,
            "inicio": CAMPANHA_INICIO.isoformat() + "Z",
            "fim": CAMPANHA_FIM.isoformat() + "Z",
            "ativa": CAMPANHA_ATIVA,
            "tempo_estimado_min": TEMPO_ESTIMADO_MIN,
        },
        "textos": TEXTOS[perfil],
        "questionario": questionario_para(perfil) if aberta else None,
    }


def extrair_campos_resumo(perfil: str, limpo: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "nps": None,
        "nps_faixa": None,
        "csat": None,
        "sistema_operacional": None,
        "whatsapp_beta": None,
    }
    if perfil == "admin":
        out["nps"] = limpo.get("A2")
        out["nps_faixa"] = limpo.get("A2_faixa")
        csat = limpo.get("A4")
        out["csat"] = csat.get("id") if isinstance(csat, dict) else None
        if isinstance(limpo.get("A16"), dict) and limpo["A16"].get("id") == "sim":
            out["whatsapp_beta"] = limpo.get("A17")
    else:
        out["nps"] = limpo.get("M4")
        out["nps_faixa"] = limpo.get("M4_faixa")
        so = limpo.get("M1")
        out["sistema_operacional"] = so.get("id") if isinstance(so, dict) else None
        if isinstance(limpo.get("M13"), dict) and limpo["M13"].get("id") == "quero":
            out["whatsapp_beta"] = limpo.get("M14")
    return out
