"""Autenticação da tela cria cadastro mínimo e grava id_base nesta operação."""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("SECRET_KEY", "test-secret")

from models import BasePreco, MLConexao, ShopeeToken
from seller_minimo_service import vincular_ml_apos_autenticacao, vincular_shopee_apos_autenticacao

ROOT = Path(__file__).resolve().parents[1]


def _web_src() -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "track_saidas_html" / "Master" / "src"
        if (candidate / "tracking-autenticacao.html").is_file():
            return candidate
    raise FileNotFoundError("track_saidas_html/Master/src")


WEB = _web_src()


class _Rows:
    def __init__(self, rows):
        self._rows = list(rows)

    def all(self):
        return list(self._rows)


class _Db:
    def __init__(self):
        self.bases: list[BasePreco] = []
        self.ml: list[MLConexao] = []
        self.shopee: list[ShopeeToken] = []
        self._next_base = 1
        self._next_ml = 1
        self._next_shopee = 1

    def add(self, obj):
        if isinstance(obj, BasePreco):
            self.bases.append(obj)
        elif isinstance(obj, MLConexao):
            self.ml.append(obj)
        elif isinstance(obj, ShopeeToken):
            self.shopee.append(obj)

    def flush(self):
        for base in self.bases:
            if getattr(base, "id_base", None) is None:
                base.id_base = self._next_base
                self._next_base += 1
        for conexao in self.ml:
            if getattr(conexao, "id", None) is None:
                conexao.id = self._next_ml
                self._next_ml += 1
        for token in self.shopee:
            if getattr(token, "id", None) is None:
                token.id = self._next_shopee
                self._next_shopee += 1

    def scalar(self, stmt):
        rows = self._consultar(stmt)
        return rows[0] if rows else None

    def scalars(self, stmt):
        return _Rows(self._consultar(stmt))

    def _sql(self, stmt) -> str:
        return " ".join(str(stmt.compile(compile_kwargs={"literal_binds": True})).lower().split())

    def _where(self, sql: str) -> str:
        if " where " not in sql:
            return ""
        trecho = sql.split(" where ", 1)[1]
        return trecho.split(" order by ", 1)[0].split(" limit ", 1)[0]

    def _consultar(self, stmt):
        sql = self._sql(stmt)
        where = self._where(sql)
        seleciona = sql.split(" from ", 1)[0]
        if "from ml_conexoes" in sql:
            rows = [c for c in self.ml if self._ml_casa(c, where)]
            rows.sort(key=lambda c: int(c.id or 0), reverse=True)
            if seleciona.strip() == "select ml_conexoes.id":
                return [c.id for c in rows]
            return rows
        if "from shopee_tokens" in sql:
            rows = [t for t in self.shopee if self._shopee_casa(t, where)]
            rows.sort(key=lambda t: int(t.id or 0), reverse=True)
            if seleciona.strip() == "select shopee_tokens.id":
                return [t.id for t in rows]
            return rows
        if "from base" in sql:
            rows = [b for b in self.bases if self._base_casa(b, where)]
            if seleciona.strip() == "select base.id_base":
                return [b.id_base for b in rows]
            return rows
        return []

    def _ml_casa(self, conexao: MLConexao, where: str) -> bool:
        if "ml_conexoes.sub_base" in where and not self._tem_valor(where, conexao.sub_base):
            return False
        if "ml_conexoes.user_id_ml !=" in where or "ml_conexoes.user_id_ml <>" in where:
            if self._tem_valor(where, str(conexao.user_id_ml)):
                return False
        elif "ml_conexoes.user_id_ml" in where and not self._tem_valor(where, str(conexao.user_id_ml)):
            return False
        if "ml_conexoes.id_base" in where:
            if conexao.id_base is None or not self._tem_valor(where, str(conexao.id_base)):
                return False
        return True

    def _shopee_casa(self, token: ShopeeToken, where: str) -> bool:
        if "shopee_tokens.sub_base" in where and not self._tem_valor(where, token.sub_base or ""):
            return False
        if "shopee_tokens.shop_id !=" in where or "shopee_tokens.shop_id <>" in where:
            if self._tem_valor(where, str(token.shop_id)):
                return False
        elif "shopee_tokens.shop_id" in where and not self._tem_valor(where, str(token.shop_id)):
            return False
        if "shopee_tokens.id_base" in where:
            if token.id_base is None or not self._tem_valor(where, str(token.id_base)):
                return False
        return True

    def _base_casa(self, base: BasePreco, where: str) -> bool:
        if "base.sub_base" in where and not self._tem_valor(where, base.sub_base or ""):
            return False
        if "base.id_base !=" in where and self._tem_valor(where, str(base.id_base)):
            return False
        if "base.id_base =" in where and not self._tem_valor(where, str(base.id_base)):
            return False
        if "base.base =" in where:
            nome = (base.base or "").lower()
            if f"'{nome}'" not in where:
                return False
        return True

    def _tem_valor(self, sql: str, valor: str) -> bool:
        texto = str(valor)
        return f"'{texto.lower()}'" in sql or f"'{texto}'" in sql or f" {texto} " in sql or sql.endswith(f" {texto}") or f"= {texto}" in sql


def _conexao_ml(*, user_id_ml=193965131, sub_base="RUB_TEST1", nickname="ANDREEYCESAR", id_base=None, id_=15):
    return MLConexao(
        id=id_,
        sub_base=sub_base,
        user_id_ml=user_id_ml,
        user_nickname_ml=nickname,
        id_base=id_base,
        access_token="tok",
        refresh_token="ref",
        expires_at=datetime.utcnow(),
    )


def _token_shopee(*, shop_id=88, sub_base="RUB_TEST1", nome="LOJASHOP", id_base=None, id_=3):
    return ShopeeToken(
        id=id_,
        shop_id=shop_id,
        sub_base=sub_base,
        shop_name=nome,
        id_base=id_base,
        access_token="tok",
        refresh_token="ref",
        expires_at=datetime.utcnow(),
    )


def _base(*, id_base, nome, sub_base="RUB_TEST1", entrega=False, ativo=True):
    return BasePreco(
        id_base=id_base,
        base=nome,
        sub_base=sub_base,
        ativo=ativo,
        entrega_pedidos=entrega,
        cobranca_seller=False,
        shopee=0,
        ml=0,
        avulso=0,
    )


def test_ml_sem_cadastro_cria_cliente_com_nickname():
    db = _Db()
    conexao = _conexao_ml()
    db.add(conexao)
    id_base = vincular_ml_apos_autenticacao(db, "RUB_TEST1", 193965131, nickname="ANDREEYCESAR")
    assert id_base is not None
    assert conexao.id_base == id_base
    assert len(db.bases) == 1
    assert db.bases[0].base == "ANDREEYCESAR"
    assert db.bases[0].sub_base == "RUB_TEST1"
    assert db.bases[0].cobranca_seller is True


def test_ml_reautorizacao_preserva_vinculo():
    db = _Db()
    base = _base(id_base=202, nome="Seller antigo")
    conexao = _conexao_ml(id_base=202)
    db.add(base)
    db.add(conexao)
    db._next_base = 203
    id_base = vincular_ml_apos_autenticacao(db, "RUB_TEST1", 193965131, nickname="ANDREEYCESAR")
    assert id_base == 202
    assert conexao.id_base == 202
    assert base.base == "Seller antigo"
    assert base.cobranca_seller is True
    assert len(db.bases) == 1


def test_ml_reusa_cliente_livre_com_mesmo_nickname():
    db = _Db()
    base = _base(id_base=40, nome="ANDREEYCESAR")
    conexao = _conexao_ml()
    db.add(base)
    db.add(conexao)
    db._next_base = 41
    id_base = vincular_ml_apos_autenticacao(db, "RUB_TEST1", 193965131, nickname="ANDREEYCESAR")
    assert id_base == 40
    assert conexao.id_base == 40
    assert base.cobranca_seller is True
    assert len(db.bases) == 1


def test_ml_nao_rouba_cliente_de_outra_conta():
    db = _Db()
    base = _base(id_base=40, nome="ANDREEYCESAR")
    outra = _conexao_ml(user_id_ml=111, nickname="OUTRA", id_base=40, id_=9)
    conexao = _conexao_ml()
    db.add(base)
    db.add(outra)
    db.add(conexao)
    db._next_base = 41
    id_base = vincular_ml_apos_autenticacao(db, "RUB_TEST1", 193965131, nickname="ANDREEYCESAR")
    assert id_base == 41
    assert conexao.id_base == 41
    assert outra.id_base == 40
    assert db.bases[-1].base == "Mercado Livre 193965131"


def test_ml_nao_vincula_base_parceira():
    db = _Db()
    base = _base(id_base=40, nome="ANDREEYCESAR", entrega=True)
    conexao = _conexao_ml()
    db.add(base)
    db.add(conexao)
    id_base = vincular_ml_apos_autenticacao(db, "RUB_TEST1", 193965131, nickname="ANDREEYCESAR")
    assert id_base is None
    assert conexao.id_base is None
    assert base.entrega_pedidos is True
    assert base.cobranca_seller is False
    assert len(db.bases) == 1


def test_ml_nao_reusa_cliente_de_outra_operacao():
    db = _Db()
    outra = _base(id_base=40, nome="ANDREEYCESAR", sub_base="GIRO")
    conexao = _conexao_ml()
    db.add(outra)
    db.add(conexao)
    db._next_base = 41
    id_base = vincular_ml_apos_autenticacao(db, "RUB_TEST1", 193965131, nickname="ANDREEYCESAR")
    assert id_base == 41
    assert conexao.id_base == 41
    assert outra.id_base == 40
    assert db.bases[-1].sub_base == "RUB_TEST1"


def test_shopee_sem_cadastro_cria_cliente_com_nome_da_loja():
    db = _Db()
    token = _token_shopee()
    db.add(token)
    id_base = vincular_shopee_apos_autenticacao(db, "RUB_TEST1", 88, nickname="LOJASHOP")
    assert id_base is not None
    assert token.id_base == id_base
    assert db.bases[0].base == "LOJASHOP"
    assert db.bases[0].cobranca_seller is True


def test_callback_autenticacao_chama_vinculo_minimo():
    ml = (ROOT / "ml_int_routes.py").read_text(encoding="utf-8")
    shopee = (ROOT / "shopee_routes.py").read_text(encoding="utf-8")
    assert "vincular_ml_apos_autenticacao" in ml
    assert "vincular_shopee_apos_autenticacao" in shopee
    assert "if (\n        onboarding_ctx is None" in ml
    html = (WEB / "tracking-autenticacao.html").read_text(encoding="utf-8")
    js = (WEB / "assets" / "js" / "pages" / "tracking-autenticacao.js").read_text(encoding="utf-8")
    assert "já fica associada a um cadastro com o nome da loja" in html
    assert "Associar a um cliente é opcional" not in js
    assert "vincular_ml_apos_autenticacao" in (ROOT / "ml_int_service.py").read_text(encoding="utf-8")
    assert "vincular_shopee_apos_autenticacao" in (ROOT / "shopee_int_service.py").read_text(encoding="utf-8")
    assert "tracking-autenticacao.js?v=5" in html
    assert "Não associado" in js
