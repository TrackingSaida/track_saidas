"""Remoção de autenticação ML/Shopee restrita à sub_base da sessão."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret")

from autenticacao_conexao_service import remover_autenticacao_ml, remover_autenticacao_shopee

ROOT = Path(__file__).resolve().parents[1]


def _web_src() -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "track_saidas_html" / "Master" / "src"
        if (candidate / "tracking-autenticacao.html").is_file():
            return candidate
    raise FileNotFoundError("track_saidas_html/Master/src")


WEB = _web_src()


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)


class _Db:
    def __init__(self, conexoes=None, tokens=None, usos=None):
        self.conexoes = list(conexoes or [])
        self.tokens = list(tokens or [])
        self.usos = list(usos or [])
        self.deleted = []
        self.committed = False

    def scalars(self, stmt):
        texto = str(stmt)
        if "ml_conexoes" in texto:
            return _Result(self.conexoes)
        if "shopee_tokens" in texto:
            return _Result(self.tokens)
        if "seller_convite_uso" in texto:
            return _Result(self.usos)
        return _Result([])

    def scalar(self, _stmt):
        return None

    def delete(self, row):
        self.deleted.append(row)

    def commit(self):
        self.committed = True


def test_remove_somente_conexoes_da_sub_base(monkeypatch):
    monkeypatch.setattr("hub_flags.hub_accounts_enabled", lambda: False)
    local = SimpleNamespace(id=1, sub_base="SB1", user_id_ml=10, id_base=7)
    db = _Db(conexoes=[local])
    out = remover_autenticacao_ml(db, "SB1", 10)
    assert out["ok"] is True
    assert db.deleted == [local]
    assert db.committed is True


def test_outra_operacao_nao_encontra_conta(monkeypatch):
    monkeypatch.setattr("hub_flags.hub_accounts_enabled", lambda: False)
    db = _Db(conexoes=[])
    with pytest.raises(HTTPException) as exc:
        remover_autenticacao_ml(db, "SB2", 10)
    assert exc.value.status_code == 404
    assert db.deleted == []
    assert db.committed is False


def test_remove_shopee_e_limpa_uso_em_andamento(monkeypatch):
    monkeypatch.setattr("hub_flags.hub_accounts_enabled", lambda: False)
    token = SimpleNamespace(id=3, sub_base="SB1", shop_id=55, id_base=8)
    uso = SimpleNamespace(ml_autorizado=True, shopee_autorizado=True, portal_criado=False, portal_pulado=False)
    db = _Db(tokens=[token], usos=[uso])
    remover_autenticacao_shopee(db, "SB1", 55)
    assert db.deleted == [token]
    assert uso.shopee_autorizado is False
    assert uso.ml_autorizado is True


def test_tela_autenticacao_tem_remover():
    html = (WEB / "tracking-autenticacao.html").read_text(encoding="utf-8")
    js = (WEB / "assets" / "js" / "pages" / "tracking-autenticacao.js").read_text(encoding="utf-8")
    ajuda = (WEB / "assets" / "js" / "pages" / "page-help.js").read_text(encoding="utf-8")
    ml = (ROOT / "ml_int_routes.py").read_text(encoding="utf-8")
    shopee = (ROOT / "shopee_routes.py").read_text(encoding="utf-8")
    assert "tracking-autenticacao.js?v=5" in html
    assert "textoConflitoCobertura" in js
    assert "Áreas em conflito" in js
    assert "Remover autenticação" in js
    assert 'class="conta-acoes"' in js
    assert "conta-acoes" in html
    assert 'method: "DELETE"' in js
    assert "Não associado" in js
    assert "Remover autenticação interrompe a importação" in ajuda
    assert '@router.delete("/sellers/{user_id_ml:int}")' in ml
    assert '@router.delete("/sellers/{shop_id:int}")' in shopee
    assert "MLConexao.sub_base == sub" in (ROOT / "autenticacao_conexao_service.py").read_text(encoding="utf-8")
