"""Separação de endereço de planilha (LogManager/Traken) para rota."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from cep_routes import _fetch_brasilapi, _fetch_viacep
from geocode_utils import normalize_cep

_CEP_RE = re.compile(r"(\d{5}-?\d{3})\s*$")
_UF_RE = re.compile(r"(?:^|[\s,\-])([A-Za-z]{2})\s*$")
_NUM_RE = re.compile(
    r"(?i)(?:^|\s)(?:n[º°o]\.?\s*)?"
    r"(\d+(?:-[A-Za-z0-9]+)?[A-Za-z]?(?:/[A-Za-z0-9]+)?|s/?n\.?)"
    r"(?:\s|,|$)"
)
_COMPL_HINTS = (
    "bloco",
    "bl ",
    "bl.",
    "apto",
    "apt.",
    "apartamento",
    "casa dos fundos",
    "fundos",
    "sala",
    "loja",
    "complemento",
)

_CEP_CACHE: Dict[str, Optional[Dict[str, str]]] = {}


def _strip_accents(text: str) -> str:
    raw = unicodedata.normalize("NFD", text or "")
    return "".join(c for c in raw if unicodedata.category(c) != "Mn")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", _strip_accents((text or "").strip().lower()))


@dataclass
class EnderecoSeparado:
    rua: str = ""
    numero: str = ""
    complemento: str = ""
    bairro: str = ""
    cidade: str = ""
    estado: str = ""
    cep: str = ""
    endereco_formatado: str = ""
    completo: bool = False
    fonte_cep: Optional[str] = None
    erros: list[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "rua": self.rua or None,
            "numero": self.numero or None,
            "complemento": self.complemento or None,
            "bairro": self.bairro or None,
            "cidade": self.cidade or None,
            "estado": self.estado or None,
            "cep": self.cep or None,
            "endereco_formatado": self.endereco_formatado or None,
            "completo": self.completo,
            "fonte_cep": self.fonte_cep,
        }


def consultar_cep(cep: str) -> Optional[Dict[str, str]]:
    """Consulta CEP com cache em memória (ViaCEP → BrasilAPI)."""
    digits = normalize_cep(cep)
    if len(digits) != 8:
        return None
    if digits in _CEP_CACHE:
        return _CEP_CACHE[digits]
    data = _fetch_viacep(digits)
    fonte = "viacep"
    if data is None:
        data = _fetch_brasilapi(digits)
        fonte = "brasilapi"
    if not isinstance(data, dict):
        _CEP_CACHE[digits] = None
        return None
    out = {
        "cep": digits,
        "logradouro": str(data.get("logradouro") or "").strip(),
        "bairro": str(data.get("bairro") or "").strip(),
        "localidade": str(data.get("localidade") or "").strip(),
        "uf": str(data.get("uf") or "").strip().upper()[:2],
        "fonte": fonte,
    }
    _CEP_CACHE[digits] = out
    return out


def _extrair_cep(texto: str) -> tuple[str, str]:
    m = _CEP_RE.search(texto or "")
    if not m:
        return "", (texto or "").strip()
    cep = normalize_cep(m.group(1))
    resto = (texto or "")[: m.start()].rstrip(" ,.-")
    return cep, resto


def _extrair_uf(texto: str) -> tuple[str, str]:
    raw = (texto or "").strip()
    # padrão "Cidade - SP" ou "Cidade, SP"
    m = re.search(r"[,\-\s]+([A-Za-z]{2})\s*$", raw)
    if not m:
        return "", raw
    uf = m.group(1).upper()
    if uf not in _UFS_BR:
        return "", raw
    resto = raw[: m.start()].rstrip(" ,.-")
    return uf, resto


_UFS_BR = {
    "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS", "MG",
    "PA", "PB", "PR", "PE", "PI", "RJ", "RN", "RS", "RO", "RR", "SC", "SP", "SE", "TO",
}


def _extrair_numero(texto: str) -> tuple[str, str, str]:
    """Retorna (rua, numero, resto_depois_do_numero)."""
    raw = (texto or "").strip()
    if not raw:
        return "", "", ""
    m = _NUM_RE.search(raw)
    if not m:
        return raw, "", ""
    numero = m.group(1).strip()
    if numero.lower().replace(".", "").replace("/", "") in {"sn", "s/n"}:
        numero = "s/n"
    rua = raw[: m.start()].strip(" ,.-")
    resto = raw[m.end() :].strip(" ,.-")
    return rua, numero, resto


def _cut_suffix_ci(text: str, suffix: str) -> tuple[str, bool]:
    """Remove sufixo (case/acento-insensitive) do final de text."""
    if not text or not suffix:
        return text, False
    t_n = _norm(text)
    s_n = _norm(suffix)
    idx = t_n.rfind(s_n)
    if idx < 0:
        return text, False
    # corta pelo comprimento proporcional aproximado no texto original
    # usa busca case-insensitive no original
    m = re.search(re.escape(suffix), text, flags=re.I)
    if not m:
        # fallback: corta pelo índice normalizado (pode falhar com acentos)
        return text[:idx].rstrip(" ,.-"), True
    # pega a última ocorrência
    last = None
    for m in re.finditer(re.escape(suffix), text, flags=re.I):
        last = m
    if last is None:
        return text, False
    return text[: last.start()].rstrip(" ,.-"), True


def _separar_bairro_cidade_complemento(
    resto: str,
    *,
    cidade_cep: str = "",
    bairro_cep: str = "",
) -> tuple[str, str, str]:
    """Separa complemento / bairro / cidade a partir do trecho pós-número."""
    text = (resto or "").strip()
    if not text:
        return "", (bairro_cep or "").strip(), (cidade_cep or "").strip()

    cidade = (cidade_cep or "").strip()
    bairro = (bairro_cep or "").strip()
    complemento = ""

    text_sem_cidade = text
    if cidade:
        text_sem_cidade, ok = _cut_suffix_ci(text, cidade)
        if not ok:
            text_sem_cidade = text

    if bairro:
        bairro_n = _norm(bairro)
        rest_n = _norm(text_sem_cidade)
        if bairro_n and bairro_n in rest_n:
            before, _ = _cut_suffix_ci(text_sem_cidade, bairro)
            # também tenta remover do início
            if _norm(before) == rest_n:
                m = re.search(re.escape(bairro), text_sem_cidade, flags=re.I)
                if m:
                    before = (
                        text_sem_cidade[: m.start()] + " " + text_sem_cidade[m.end() :]
                    ).strip(" ,.-")
            if before:
                complemento = before
        elif text_sem_cidade:
            # CEP trouxe bairro diferente do texto — usa o texto como bairro
            bairro = text_sem_cidade
    else:
        # sem bairro do CEP: detecta complemento por palavras-chave
        lower = _norm(text_sem_cidade)
        split_at = -1
        for hint in _COMPL_HINTS:
            idx = lower.find(hint)
            if idx >= 0 and (split_at < 0 or idx < split_at):
                split_at = idx
        if split_at > 0:
            # bairro antes do complemento
            # reconstruir com comprimento aproximado
            bairro = text_sem_cidade[:split_at].rstrip(" ,.-")
            complemento = text_sem_cidade[split_at:].strip(" ,.-")
        elif split_at == 0:
            # começa com complemento; tenta achar bairro depois (ex.: Bl 10 Jardim X)
            tokens = text_sem_cidade.split()
            # se houver "Jardim/Vila/Parque", corta ali
            bairro_start = None
            for i, tok in enumerate(tokens):
                if _norm(tok) in {"jardim", "vila", "parque", "residencial", "conjunto", "bairro"}:
                    bairro_start = i
                    break
            if bairro_start is not None and bairro_start > 0:
                complemento = " ".join(tokens[:bairro_start]).strip()
                bairro = " ".join(tokens[bairro_start:]).strip()
            else:
                complemento = text_sem_cidade
                bairro = ""
        elif text_sem_cidade:
            bairro = text_sem_cidade

    return complemento.strip(), bairro.strip(), cidade.strip()


def montar_endereco_formatado(
    *,
    rua: str = "",
    numero: str = "",
    complemento: str = "",
    bairro: str = "",
    cidade: str = "",
    estado: str = "",
    cep: str = "",
) -> str:
    parts = [p for p in [rua, numero, complemento, bairro, cidade, estado, cep] if (p or "").strip()]
    return ", ".join(parts)


def separar_endereco(texto: str, *, consultar: bool = True) -> EnderecoSeparado:
    """Separa endereço em linha única no padrão LogManager."""
    out = EnderecoSeparado()
    raw = re.sub(r"\s+", " ", (texto or "").strip())
    if not raw:
        out.erros.append("Endereço vazio.")
        return out

    cep, sem_cep = _extrair_cep(raw)
    out.cep = f"{cep[:5]}-{cep[5:]}" if len(cep) == 8 else cep

    uf, sem_uf = _extrair_uf(sem_cep)
    out.estado = uf

    cidade_cep = ""
    bairro_cep = ""
    logradouro_cep = ""
    if consultar and len(cep) == 8:
        info = consultar_cep(cep)
        if info:
            cidade_cep = info.get("localidade") or ""
            bairro_cep = info.get("bairro") or ""
            logradouro_cep = info.get("logradouro") or ""
            out.fonte_cep = info.get("fonte")
            if not out.estado and info.get("uf"):
                out.estado = info["uf"]

    rua, numero, resto = _extrair_numero(sem_uf)
    if not rua and logradouro_cep:
        rua = logradouro_cep
    out.rua = rua
    out.numero = numero

    complemento, bairro, cidade = _separar_bairro_cidade_complemento(
        resto, cidade_cep=cidade_cep, bairro_cep=bairro_cep
    )
    out.complemento = complemento
    out.bairro = bairro
    out.cidade = cidade or cidade_cep

    # se ainda sem cidade e o resto inteiro parece cidade
    if not out.cidade and not numero and sem_uf:
        out.cidade = sem_uf

    out.endereco_formatado = montar_endereco_formatado(
        rua=out.rua,
        numero=out.numero,
        complemento=out.complemento,
        bairro=out.bairro,
        cidade=out.cidade,
        estado=out.estado,
        cep=out.cep,
    )
    out.completo = bool(
        out.rua
        and out.numero
        and out.bairro
        and out.cidade
        and out.estado
        and len(normalize_cep(out.cep)) == 8
    )
    if not out.completo:
        faltam = []
        if not out.rua:
            faltam.append("rua")
        if not out.numero:
            faltam.append("número")
        if not out.bairro:
            faltam.append("bairro")
        if not out.cidade:
            faltam.append("cidade")
        if not out.estado:
            faltam.append("UF")
        if len(normalize_cep(out.cep)) != 8:
            faltam.append("CEP")
        if faltam:
            out.erros.append("Endereço incompleto: " + ", ".join(faltam) + ".")
    return out
