from datetime import datetime, timezone, timedelta

from upload_storage_utils import (
    MAX_FOTOS_POR_EVENTO_TENTATIVA,
    build_foto_item,
    count_fotos_for_evento_tentativa,
    extract_foto_keys,
    find_foto_item,
    infer_evento_from_key,
    parse_foto_items,
    serialize_foto_items,
    tem_foto_evento_apos,
)


def test_parse_legacy_string_and_array():
    assert extract_foto_keys("saida/1/entregue/a.jpg") == ["saida/1/entregue/a.jpg"]
    items = parse_foto_items('["saida/1/ausente/a.jpg","saida/1/ausente/b.jpg"]')
    assert [i["key"] for i in items] == ["saida/1/ausente/a.jpg", "saida/1/ausente/b.jpg"]
    # Path tipado sem metadata: infere evento pela pasta da key.
    assert [i["evento"] for i in items] == ["ausente", "ausente"]


def test_infer_evento_from_key_e_coerce_legacy_dict():
    assert infer_evento_from_key("saida/9/devolucao/x.jpg") == "devolucao"
    assert infer_evento_from_key("saida/pending/lancar_avulso/y.jpg") == "lancar_avulso"
    assert infer_evento_from_key("saida/1/outro/z.jpg") is None
    items = parse_foto_items(
        '[{"key":"saida/1/devolucao/old.jpg","evento":"legacy","tentativa":1}]'
    )
    assert items[0]["evento"] == "devolucao"


def test_coerce_path_vence_metadata_conflitante():
    items = parse_foto_items(
        '[{"key":"saida/1/devolucao/x.jpg","evento":"entregue","tentativa":1}]'
    )
    assert items[0]["evento"] == "devolucao"


def test_parse_typed_objects_and_idempotency_lookup():
    payload = serialize_foto_items(
        [
            build_foto_item(key="saida/1/ausente/a.jpg", evento="ausente", tentativa=1, photo_id="p1"),
            build_foto_item(key="saida/1/entregue/b.jpg", evento="entregue", tentativa=2, photo_id="p2"),
        ]
    )
    items = parse_foto_items(payload)
    assert extract_foto_keys(payload) == ["saida/1/ausente/a.jpg", "saida/1/entregue/b.jpg"]
    assert find_foto_item(items, photo_id="p1")["key"] == "saida/1/ausente/a.jpg"
    assert find_foto_item(items, key="saida/1/entregue/b.jpg")["photo_id"] == "p2"
    assert count_fotos_for_evento_tentativa(items, "ausente", 1) == 1
    assert count_fotos_for_evento_tentativa(items, "entregue", 2) == 1
    assert MAX_FOTOS_POR_EVENTO_TENTATIVA == 3


def test_build_foto_item_preserva_devolucao_e_lancar_avulso():
    assert build_foto_item(key="saida/1/devolucao/a.jpg", evento="devolucao", tentativa=1)["evento"] == "devolucao"
    assert (
        build_foto_item(key="saida/1/lancar_avulso/a.jpg", evento="lancar_avulso", tentativa=1)["evento"]
        == "lancar_avulso"
    )
    assert build_foto_item(key="saida/1/x/a.jpg", evento="desconhecido", tentativa=1)["evento"] == "legacy"


def test_tem_foto_evento_apos_exige_created_at_posterior():
    base = datetime(2026, 3, 11, 12, 0, 0, tzinfo=timezone.utc)
    antiga = build_foto_item(
        key="saida/1/devolucao/old.jpg",
        evento="devolucao",
        tentativa=1,
        created_at=(base - timedelta(hours=1)).isoformat(),
    )
    nova = build_foto_item(
        key="saida/1/devolucao/new.jpg",
        evento="devolucao",
        tentativa=1,
        created_at=(base + timedelta(minutes=5)).isoformat(),
    )
    assert tem_foto_evento_apos([antiga], evento="devolucao", after_ts=None) is True
    assert tem_foto_evento_apos([antiga], evento="devolucao", after_ts=base) is False
    assert tem_foto_evento_apos([antiga, nova], evento="devolucao", after_ts=base) is True
    assert tem_foto_evento_apos([nova], evento="entregue", after_ts=base) is False
