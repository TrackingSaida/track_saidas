"""Pendentes mobile: legado 'saiu' com motoboy não pode sumir da lista."""

from saida_operacional_pure import (
    STATUS_EM_ROTA,
    STATUS_PENDENTE_MOBILE,
    STATUS_PODE_INICIAR_ROTA,
    STATUS_SAIU_PARA_ENTREGA,
    status_persistido_com_motoboy,
)


def _normalizar_status_saida_leve(raw: str) -> str:
    """Espelho mínimo do legado usado no PATCH (evita importar saidas_routes no teste)."""
    lower = (raw or "").strip().lower()
    if lower in ("saiu", "saiu para entrega", "saiu pra entrega"):
        return "saiu"
    if lower in ("saiu_para_entrega",):
        return STATUS_SAIU_PARA_ENTREGA
    if lower == "em_rota":
        return STATUS_EM_ROTA
    if lower == "entregue":
        return "ENTREGUE"
    return (raw or "").strip()


def _status_apos_patch_com_motoboy(raw_status: str, *, motoboy_id: int | None) -> str:
    novo = _normalizar_status_saida_leve(raw_status)
    return status_persistido_com_motoboy(novo, motoboy_id=motoboy_id)


def test_patch_com_motoboy_promove_saiu_legado_para_canonico():
    assert _status_apos_patch_com_motoboy("saiu", motoboy_id=360) == STATUS_SAIU_PARA_ENTREGA
    assert _status_apos_patch_com_motoboy("Saiu para entrega", motoboy_id=360) == STATUS_SAIU_PARA_ENTREGA
    assert _status_apos_patch_com_motoboy("saiu", motoboy_id=None) == "saiu"


def test_patch_nao_altera_em_rota_nem_entregue():
    assert _status_apos_patch_com_motoboy("EM_ROTA", motoboy_id=360) == "EM_ROTA"
    assert _status_apos_patch_com_motoboy("ENTREGUE", motoboy_id=360) == "ENTREGUE"


def test_confirmacao_on_ainda_casa_com_canonico_apos_promocao():
    promovido = _status_apos_patch_com_motoboy("saiu", motoboy_id=1)
    assert promovido == STATUS_SAIU_PARA_ENTREGA
    # Bloco confirmação ON eleva SAIU_PARA_ENTREGA/saiu → AGUARDANDO; canônico entra no if.
    assert promovido in (STATUS_SAIU_PARA_ENTREGA, "saiu")
    assert "AGUARDANDO_CONFIRMACAO_SAIDA" not in STATUS_PENDENTE_MOBILE


def test_filtros_mobile_incluem_saiu_legado():
    assert STATUS_PENDENTE_MOBILE == (STATUS_SAIU_PARA_ENTREGA, "saiu", STATUS_EM_ROTA)
    assert STATUS_PODE_INICIAR_ROTA == (STATUS_SAIU_PARA_ENTREGA, "saiu")
    assert "saiu" in STATUS_PENDENTE_MOBILE
    assert "AGUARDANDO_CONFIRMACAO_SAIDA" not in STATUS_PENDENTE_MOBILE
