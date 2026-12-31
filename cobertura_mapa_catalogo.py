"""Catálogo ROTEVO de cobertura: zonas do Flex em São Paulo e Grande São Paulo.

Nomes e bairros seguem a página oficial de áreas do Envios Flex.
Prefixos vêm das faixas de CEP dos Correios. Área partida usa prefixo mais longo
para não gravar o mesmo bloco em duas zonas.
"""
from __future__ import annotations

from typing import Any

# (codigo, nome, municipio, grupo, prefixos, bairros)
_RAW: list[tuple[str, str, str, str, str, tuple[str, ...]]] = [
    (
        "zona-central",
        "Zona Central",
        "São Paulo",
        "capital",
        "010,011,012,013,014,015",
        (
            "Barra Funda",
            "Bela Vista",
            "Bom Retiro",
            "Cambuci",
            "Consolação",
            "Jardim Paulista",
            "Liberdade",
            "República",
            "Santa Cecília",
            "Sé",
        ),
    ),
    (
        "zona-norte-1",
        "Zona Norte 1",
        "São Paulo",
        "capital",
        "020,021,022",
        ("Jaçana", "Santana", "Tucuruvi", "Vila Maria", "Vila Guilherme", "Vila Medeiros"),
    ),
    (
        "zona-norte-2",
        "Zona Norte 2",
        "São Paulo",
        "capital",
        "024,025,026,027",
        ("Cachoeirinha", "Casa Verde", "Limão", "Mandaqui"),
    ),
    (
        "zona-norte-3",
        "Zona Norte 3",
        "São Paulo",
        "capital",
        "029,051",
        ("Freguesia do O", "Pirituba"),
    ),
    (
        "zona-sul-1",
        "Zona Sul 1",
        "São Paulo",
        "capital",
        "040,041,045",
        ("Itaim Bibi", "Moema", "Saude", "Vila Mariana"),
    ),
    (
        "zona-sul-2",
        "Zona Sul 2",
        "São Paulo",
        "capital",
        "042",
        ("Cursino", "Ipiranga", "Sacomã"),
    ),
    (
        "zona-sul-3",
        "Zona Sul 3",
        "São Paulo",
        "capital",
        "043,044,046,047",
        (
            "Campo Belo",
            "Campo Grande",
            "Cidade Ademar",
            "Jabaquara",
            "Jardim São Luis",
            "Santo Amaro",
            "Socorro",
        ),
    ),
    (
        "zona-leste-1",
        "Zona Leste 1",
        "São Paulo",
        "capital",
        "030,031,033,034",
        (
            "Agua Rasa",
            "Aricanduva",
            "Belém",
            "Brás",
            "Carrao",
            "Mooca",
            "Pari",
            "Tatuapé",
            "Vila Formosa",
        ),
    ),
    (
        "zona-leste-2",
        "Zona Leste 2",
        "São Paulo",
        "capital",
        "032,039,083",
        ("São Lucas", "Sapopemba", "São Mateus", "Vila Prudente"),
    ),
    (
        "zona-leste-3",
        "Zona Leste 3",
        "São Paulo",
        "capital",
        "035,036,037",
        (
            "Artur Alvim",
            "Cangaiba",
            "Cidade Lider",
            "Penha",
            "Ponte Rasa",
            "Vila Matilde",
            "Vila Prudente",
        ),
    ),
    (
        "zona-leste-4",
        "Zona Leste 4",
        "São Paulo",
        "capital",
        "038,080,082",
        (
            "Ermelino Matarazzo",
            "Itaquera",
            "José Bonifácio",
            "Parque Do Carmo",
            "São Miguel Paulista",
            "Vila Jacuí",
        ),
    ),
    (
        "zona-leste-5",
        "Zona Leste 5",
        "São Paulo",
        "capital",
        "081,084",
        ("Guaianases", "Itaim Paulista", "Jardim Helena", "Lajeado", "Vila Curuçá"),
    ),
    (
        "zona-oeste-1",
        "Zona Oeste 1",
        "São Paulo",
        "capital",
        "050,054",
        ("Alto de Pinheiros", "Lapa", "Pinheiros", "Perdizes", "Vila Leopoldina"),
    ),
    (
        "zona-oeste-2",
        "Zona Oeste 2",
        "São Paulo",
        "capital",
        "053,055",
        ("Butantã", "Jaguaré", "Raposo Tavares", "Rio Pequeno"),
    ),
    (
        "zona-oeste-3",
        "Zona Oeste 3",
        "São Paulo",
        "capital",
        "056,057",
        ("Campo Limpo", "Morumbi", "Vila Andrade", "Vila Sonia"),
    ),
    ("barueri-1", "Barueri 1", "Barueri", "grande_sp", "0640,0641,0642,0643,0644", ()),
    ("barueri-2", "Barueri 2", "Barueri", "grande_sp", "0645,0646,0647,0648,0649", ()),
    ("capoao", "Capoão", "São Paulo", "grande_sp", "058", ()),
    ("carapicuiba", "Carapicuíba", "Carapicuíba", "grande_sp", "063", ()),
    ("cotia", "Cotia", "Cotia", "grande_sp", "", ()),
    ("diadema", "Diadema", "Diadema", "grande_sp", "0990,0991,0992,0993,0994", ()),
    ("diadema-2", "Diadema 2", "Diadema", "grande_sp", "0995,0996,0997,0998,0999", ()),
    ("embu-1", "Embu das Artes 1", "Embu das Artes", "grande_sp", "0680,0681,0682", ()),
    ("embu-2", "Embu das Artes 2", "Embu das Artes", "grande_sp", "0683,0684", ()),
    ("guarulhos-1", "Guarulhos 1", "Guarulhos", "grande_sp", "070", ()),
    ("guarulhos-2", "Guarulhos 2", "Guarulhos", "grande_sp", "071", ()),
    ("guarulhos-3", "Guarulhos 3", "Guarulhos", "grande_sp", "072", ()),
    ("guarulhos-4", "Guarulhos 4", "Guarulhos", "grande_sp", "073", ()),
    ("interlagos-2", "Interlagos 2", "São Paulo", "grande_sp", "048,049", ()),
    ("itaqua", "Itaquaquecetuba", "Itaquaquecetuba", "grande_sp", "0857,0858,0859", ()),
    ("maua", "Maua", "Mauá", "grande_sp", "093", ()),
    ("osasco-1", "Osasco 1", "Osasco", "grande_sp", "060", ()),
    ("osasco-2", "Osasco 2", "Osasco", "grande_sp", "061", ()),
    ("osasco-3", "Osasco 3", "Osasco", "grande_sp", "062", ()),
    ("perus", "Perus", "São Paulo", "grande_sp", "0520,0521,0522,0523,0524", ()),
    ("perus-norte", "Perus Norte", "São Paulo", "grande_sp", "0525,0526,0527,0528,0529", ()),
    ("santo-andre-1", "Santo André 1", "Santo André", "grande_sp", "090", ()),
    ("santo-andre-2", "Santo André 2", "Santo André", "grande_sp", "091", ()),
    ("santo-andre-3", "Santo André 3", "Santo André", "grande_sp", "092", ()),
    ("sao-bernardo-1", "São Bernardo 1", "São Bernardo do Campo", "grande_sp", "096,097", ()),
    ("sao-bernardo-2", "São Bernardo 2", "São Bernardo do Campo", "grande_sp", "098", ()),
    ("sao-caetano", "São Caetano", "São Caetano do Sul", "grande_sp", "095", ()),
    ("taboao", "Taboão", "Taboão da Serra", "grande_sp", "0675,0676,0677,0678,0679", ()),
    ("aruja", "Arujá", "Arujá", "grande_sp", "074", ()),
    ("caieiras", "Caieiras", "Caieiras", "grande_sp", "0770,0771,0772,0773,0774", ()),
    ("cajamar-jordanesia", "Cajamar Jordanesia", "Cajamar", "grande_sp", "0776", ()),
    ("cajamar-sur", "Cajamar Sur", "Cajamar", "grande_sp", "0775,0777,0778,0779", ()),
    (
        "cotia-central",
        "Cotia Central",
        "Cotia",
        "grande_sp",
        "06700,06701,06702,06703,06704,06705,06706,06707",
        (),
    ),
    (
        "cotia-leste",
        "Cotia Leste",
        "Cotia",
        "grande_sp",
        "06708,06709,06710,06711,06712,06713,06714",
        (),
    ),
    (
        "cotia-norte",
        "Cotia Norte",
        "Cotia",
        "grande_sp",
        "06715,06716,06717,06718,06719,06720,06721",
        (),
    ),
    (
        "cotia-sudoeste",
        "Cotia Sudoeste",
        "Cotia",
        "grande_sp",
        "06722,06723,06724,06725,06726,06727,06728,06729",
        (),
    ),
    ("itapevi-cotia", "Itapevi Cotia", "Itapevi", "grande_sp", "0665", ()),
    ("jandira-cotia", "Jandira Cotia", "Jandira", "grande_sp", "0660,0661", ()),
    (
        "ferraz-poa",
        "Ferraz de Vasconcelos Poá",
        "Ferraz de Vasconcelos",
        "grande_sp",
        "0850,0851,0852,0853,0854,0855,0856",
        (),
    ),
    ("francisco-morato", "Francisco Morato", "Francisco Morato", "grande_sp", "079", ()),
    ("franco-rocha", "Franco da Rocha", "Franco da Rocha", "grande_sp", "078", ()),
    ("itapevi-central", "Itapevi Central", "Itapevi", "grande_sp", "0666", ()),
    ("itapevi-oeste", "Itapevi Oeste", "Itapevi", "grande_sp", "0667", ()),
    ("itapevi-norte", "Itapevi Norte", "Itapevi", "grande_sp", "0668,0669", ()),
    ("jandira-norte", "Jandira Norte", "Jandira", "grande_sp", "0662,0663,0664", ()),
    ("mairipora-central", "Mairipora Central", "Mairiporã", "grande_sp", "0760,0761,0762,0763", ()),
    ("mairipora-norte", "Mairipora Norte", "Mairiporã", "grande_sp", "0764,0765,0766", ()),
    ("mairipora-sul", "Mairipora Sul", "Mairiporã", "grande_sp", "0767,0768,0769", ()),
    ("mogi-central", "Mogi das Cruzes Central", "Mogi das Cruzes", "grande_sp", "087", ()),
    (
        "mogi-leste",
        "Mogi das Cruzes Leste",
        "Mogi das Cruzes",
        "grande_sp",
        "0880,0881,0882,0883,0884",
        (),
    ),
    (
        "mogi-suzano-norte",
        "Mogi das Cruzes Suzano Norte",
        "Mogi das Cruzes",
        "grande_sp",
        "0885,0886,0887,0888,0889",
        (),
    ),
    ("parnaiba-leste", "Santana de Paranaiba Leste", "Santana de Parnaíba", "grande_sp", "0650,0651", ()),
    ("parnaiba-central", "Santana de Paranaiba Central", "Santana de Parnaíba", "grande_sp", "0652,0653", ()),
    ("parnaiba-oeste", "Santana de Paranaiba Oeste", "Santana de Parnaíba", "grande_sp", "0654", ()),
    ("suzano-central", "Suzano Central", "Suzano", "grande_sp", "086", ()),
]


def _prefixos(texto: str) -> list[str]:
    return [p.strip() for p in (texto or "").split(",") if p.strip()]


def _salvavel(prefixos: list[str]) -> bool:
    return bool(prefixos) and all(p.isdigit() and 2 <= len(p) <= 8 for p in prefixos)


def catalogo_regioes() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for codigo, nome, municipio, grupo, prefixos, bairros in _RAW:
        prefs = _prefixos(prefixos)
        out.append(
            {
                "codigo": codigo,
                "nome": nome,
                "municipio": municipio,
                "grupo": grupo,
                "prefixos": prefs,
                "bairros": list(bairros),
                "svg_x": 0,
                "svg_y": 0,
                "svg_w": 0,
                "svg_h": 0,
                "salvavel": _salvavel(prefs),
            }
        )
    return out


def catalogo_por_codigo(codigo: str) -> dict[str, Any] | None:
    chave = (codigo or "").strip()
    for item in catalogo_regioes():
        if item["codigo"] == chave:
            return item
    return None


def catalogo_por_nome(nome: str) -> dict[str, Any] | None:
    chave = (nome or "").strip()
    if not chave:
        return None
    for item in catalogo_regioes():
        if item["nome"] == chave:
            return item
    return None


def prefixos_se_sobrepoem(a: str, b: str) -> bool:
    esq = (a or "").strip()
    dir_ = (b or "").strip()
    if not esq or not dir_:
        return False
    return esq.startswith(dir_) or dir_.startswith(esq)


def prefixo_coberto(prefixo: str, atuais: list[str] | set[str]) -> bool:
    alvo = (prefixo or "").strip()
    if not alvo:
        return False
    return any(alvo.startswith(atual) for atual in atuais if atual)


def faixa_coberta_por_prefixos(prefixo: str, prefixos: list[str] | set[str]) -> bool:
    """True quando todo CEP da faixa do prefixo já entra em algum prefixo informado."""
    alvo = "".join(ch for ch in str(prefixo or "") if ch.isdigit())
    atuais = ["".join(ch for ch in str(p or "") if ch.isdigit()) for p in prefixos or []]
    atuais = [p for p in atuais if p]
    if not alvo or not atuais:
        return False
    if any(alvo.startswith(p) for p in atuais):
        return True
    if len(alvo) >= 8:
        return False
    return all(faixa_coberta_por_prefixos(alvo + str(d), atuais) for d in range(10))
