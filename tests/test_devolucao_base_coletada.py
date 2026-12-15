"""Regras da devolução sub_base → base coletada."""
from __future__ import annotations

import json
import os

os.environ.setdefault("DATABASE_URL", "postgresql://pytest:pytest@localhost/pytest")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

from saida_historico_service import listar_historico_saida, parse_historico_payload
from saida_operacional_pure import ROTULOS_ACAO, rotulo_acao_evento


def test_rotulo_acao_devolucao_padrao():
    assert rotulo_acao_evento("devolucao") == "Devolvido à base coletada"
    assert ROTULOS_ACAO["devolucao"] == "Devolvido à base coletada"


def test_pode_devolver_pacotes_por_perfil():
    from devolucao_permissao import pode_devolver_pacotes

    assert pode_devolver_pacotes(role=1, config_ligada=True) is True
    assert pode_devolver_pacotes(role=2, config_ligada=True) is True
    assert pode_devolver_pacotes(role=0, config_ligada=True) is True
    assert pode_devolver_pacotes(role=3, config_ligada=True) is True
    assert pode_devolver_pacotes(role=1, config_ligada=False) is False

    assert (
        pode_devolver_pacotes(role=4, config_ligada=True, pode_realizar_coleta=True) is True
    )
    assert (
        pode_devolver_pacotes(role=4, config_ligada=True, pode_realizar_coleta=False) is False
    )
    assert (
        pode_devolver_pacotes(role=4, config_ligada=False, pode_realizar_coleta=True) is False
    )


def test_payload_devolucao_prioriza_base_coletada():
    data = parse_historico_payload(
        json.dumps(
            {
                "base_coletada": "Seller Alpha",
                "sub_base_nome": "SUB_LEGADA",
                "recebido_por": "Maria Silva",
            },
            ensure_ascii=False,
        )
    )
    base_nome = (
        str(data.get("base_coletada") or "").strip()
        or str(data.get("sub_base_nome") or "").strip()
    )
    assert base_nome == "Seller Alpha"
    assert str(data.get("recebido_por") or "").strip() == "Maria Silva"


def test_payload_legado_usa_sub_base_nome():
    data = parse_historico_payload(
        json.dumps({"sub_base_nome": "Minha Sub"}, ensure_ascii=False)
    )
    base_nome = (
        str(data.get("base_coletada") or "").strip()
        or str(data.get("sub_base_nome") or "").strip()
    )
    assert base_nome == "Minha Sub"


def test_tem_foto_devolucao_filtra_evento():
    from datetime import datetime, timezone, timedelta
    from upload_storage_utils import tem_foto_evento_apos

    only_entrega = [
        {"key": "saida/1/entregue/a.jpg", "evento": "entregue", "tentativa": 1},
    ]
    assert tem_foto_evento_apos(only_entrega, evento="devolucao") is False

    with_devolucao = only_entrega + [
        {
            "key": "saida/1/devolucao/b.jpg",
            "evento": "devolucao",
            "tentativa": 1,
            "created_at": "2026-03-11T12:00:00+00:00",
        },
    ]
    assert tem_foto_evento_apos(with_devolucao, evento="devolucao") is True

    after = datetime(2026, 3, 11, 12, 30, 0, tzinfo=timezone.utc)
    assert tem_foto_evento_apos(with_devolucao, evento="devolucao", after_ts=after) is False
    fresca = with_devolucao + [
        {
            "key": "saida/1/devolucao/c.jpg",
            "evento": "devolucao",
            "tentativa": 1,
            "created_at": (after + timedelta(minutes=1)).isoformat(),
        }
    ]
    assert tem_foto_evento_apos(fresca, evento="devolucao", after_ts=after) is True


def test_listar_historico_devolucao_label_e_recebido(monkeypatch):
    """Garante rótulo com base coletada e campo recebido_por no item."""
    from datetime import datetime
    from types import SimpleNamespace

    class FakeRow:
        def __init__(self):
            self.id = 10
            self.id_saida = 99
            self.evento = "devolucao"
            self.timestamp = datetime(2026, 3, 11, 12, 0, 0)
            self.status_anterior = "SAIU_PARA_ENTREGA"
            self.status_novo = "CANCELADO"
            self.user_id = 7
            self.motoboy_id_anterior = None
            self.motoboy_id_novo = None
            self.payload = json.dumps(
                {
                    "base_coletada": "Base XPTO",
                    "recebido_por": "João Receptor",
                    "observacao_ocorrencia": "Envelope lacrado",
                },
                ensure_ascii=False,
            )

    class FakeResult:
        def all(self):
            return [(FakeRow(), "Ana", "Operadora", "ana")]

    class FakeDb:
        def execute(self, *_args, **_kwargs):
            return FakeResult()

    items = listar_historico_saida(FakeDb(), 99)
    assert len(items) == 1
    item = items[0]
    assert item.acao_label == "Devolvido à Base XPTO"
    assert item.recebido_por == "João Receptor"
    assert item.observacao_ocorrencia == "Envelope lacrado"
    assert item.situacao == "CANCELADO"
