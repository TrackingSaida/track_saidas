"""Catálogo ROTEVO do mapa: São Paulo capital e Grande São Paulo.

Prefixos de 3 dígitos do CEP. Geometria SVG própria, sem mapa ou dados do Mercado Livre.
"""
from __future__ import annotations

from typing import Any

# (codigo, nome, municipio, grupo, prefixos, x, y, w, h)
_RAW: list[tuple[str, str, str, str, str, int, int, int, int]] = [
    ("sp-centro", "Centro", "São Paulo", "capital", "010,011,013,015", 210, 118, 70, 36),
    ("sp-norte", "Zona Norte", "São Paulo", "capital", "020,021,022,023,024,025,026,027,028,029", 200, 62, 90, 48),
    ("sp-leste-1", "Zona Leste 1", "São Paulo", "capital", "030,031,032,033,034,035", 292, 108, 78, 36),
    ("sp-leste-2", "Zona Leste 2", "São Paulo", "capital", "036,037,038,039,080,081,082,083,084", 292, 150, 88, 40),
    ("sp-sul-1", "Zona Sul 1", "São Paulo", "capital", "040,041,042,043,044", 188, 162, 78, 36),
    ("sp-sul-2", "Zona Sul 2", "São Paulo", "capital", "045,046,047,048,049", 188, 204, 78, 36),
    ("sp-oeste", "Zona Oeste", "São Paulo", "capital", "050,051,052,053,054,055,056,057,058", 112, 118, 88, 44),
    ("osasco", "Osasco", "Osasco", "grande_sp", "060,061,062", 78, 128, 52, 28),
    ("carapicuiba", "Carapicuíba", "Carapicuíba", "grande_sp", "063", 42, 128, 52, 28),
    ("barueri", "Barueri", "Barueri", "grande_sp", "064", 42, 92, 52, 28),
    ("santana-parnaiba", "Santana de Parnaíba", "Santana de Parnaíba", "grande_sp", "065", 8, 92, 70, 28),
    ("jandira", "Jandira e região", "Jandira", "grande_sp", "066", 8, 128, 70, 28),
    ("cotia", "Cotia", "Cotia", "grande_sp", "067", 42, 164, 52, 28),
    ("embu", "Embu das Artes e Taboão", "Embu das Artes", "grande_sp", "068", 42, 200, 70, 28),
    ("itapecerica", "Itapecerica da Serra", "Itapecerica da Serra", "grande_sp", "069", 42, 236, 78, 28),
    ("guarulhos", "Guarulhos", "Guarulhos", "grande_sp", "070,071,072", 250, 18, 78, 32),
    ("aruja", "Arujá", "Arujá", "grande_sp", "074", 336, 18, 52, 28),
    ("santa-isabel", "Santa Isabel", "Santa Isabel", "grande_sp", "075", 336, 52, 62, 28),
    ("mairipora", "Mairiporã", "Mairiporã", "grande_sp", "076", 168, 18, 70, 28),
    ("caieiras", "Caieiras", "Caieiras", "grande_sp", "077", 96, 18, 64, 28),
    ("franco-rocha", "Franco da Rocha", "Franco da Rocha", "grande_sp", "078", 96, 52, 78, 28),
    ("francisco-morato", "Francisco Morato", "Francisco Morato", "grande_sp", "079", 8, 52, 80, 28),
    ("ferraz", "Ferraz de Vasconcelos", "Ferraz de Vasconcelos", "grande_sp", "085", 384, 108, 78, 28),
    ("suzano", "Suzano", "Suzano", "grande_sp", "086", 384, 142, 62, 28),
    ("itaqua", "Itaquaquecetuba", "Itaquaquecetuba", "grande_sp", "087", 384, 176, 78, 28),
    ("mogi", "Mogi das Cruzes", "Mogi das Cruzes", "grande_sp", "088", 384, 210, 78, 28),
    ("santo-andre", "Santo André", "Santo André", "grande_sp", "090,091,092", 250, 248, 70, 32),
    ("maua", "Mauá", "Mauá", "grande_sp", "093", 328, 248, 52, 28),
    ("ribeirao-pires", "Ribeirão Pires", "Ribeirão Pires", "grande_sp", "094", 328, 282, 70, 28),
    ("sao-caetano", "São Caetano do Sul", "São Caetano do Sul", "grande_sp", "095", 250, 286, 70, 28),
    ("sao-bernardo", "São Bernardo do Campo", "São Bernardo do Campo", "grande_sp", "096,097,098", 168, 248, 74, 36),
    ("diadema", "Diadema", "Diadema", "grande_sp", "099", 168, 290, 62, 28),
]


def catalogo_regioes() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for codigo, nome, municipio, grupo, prefixos, x, y, w, h in _RAW:
        prefs = [p.strip() for p in prefixos.split(",") if p.strip()]
        out.append(
            {
                "codigo": codigo,
                "nome": nome,
                "municipio": municipio,
                "grupo": grupo,
                "prefixos": prefs,
                "svg_x": x,
                "svg_y": y,
                "svg_w": w,
                "svg_h": h,
                "salvavel": bool(prefs) and all(len(p) == 3 and p.isdigit() for p in prefs),
            }
        )
    return out


def catalogo_por_codigo(codigo: str) -> dict[str, Any] | None:
    chave = (codigo or "").strip()
    for item in catalogo_regioes():
        if item["codigo"] == chave:
            return item
    return None
