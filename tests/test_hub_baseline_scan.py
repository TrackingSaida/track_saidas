"""INT-00: bipagem sem HTTP externo. Latência ao vivo exige banco de homologação."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SCAN_FILES = (
    "saidas_routes.py",
    "entradas_routes.py",
    "coletas.py",
    "mobile_entregas_routes.py",
)

FORBIDDEN_HTTP = (
    "api.mercadolibre.com",
    "mercadolivre.com.br",
    "partner.shopeemobile.com",
    "openplatform.shopee",
)


def test_bipagem_nao_chama_marketplace():
    for name in SCAN_FILES:
        text = (ROOT / name).read_text(encoding="utf-8")
        for needle in FORBIDDEN_HTTP:
            assert needle not in text, f"{name} contém chamada externa {needle}"


def test_lookup_operacional_continua_por_tenant():
    saidas = (ROOT / "saidas_routes.py").read_text(encoding="utf-8")
    entradas = (ROOT / "entradas_routes.py").read_text(encoding="utf-8")
    mobile = (ROOT / "mobile_entregas_routes.py").read_text(encoding="utf-8")
    coletas = (ROOT / "coletas.py").read_text(encoding="utf-8")
    assert "Saida.sub_base == sub_base" in saidas
    assert "Saida.sub_base == sub_base" in entradas
    assert "Saida.sub_base == sub_base" in mobile
    assert "Saida.sub_base == sub_base" in coletas


# Inventário estático do caminho crítico (sem flags do Hub):
# coleta: SELECT saidas por sub_base+codigos; INSERT/UPDATE local.
# entrada/saída/mobile: 1 SELECT por (sub_base, codigo); INSERT se inexistente.
# Com Hub ligado: +1 SELECT indexado de propriedade canônica, ainda sem HTTP externo.
# P50/P95/P99 ao vivo não foram medidos neste ambiente: DATABASE_URL ausente.
BASELINE_HTTP_EXTERNO = 0
BASELINE_LOOKUP_LOCAL = 1
