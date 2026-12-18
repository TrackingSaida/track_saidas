"""Separação de endereço de planilha (LogManager/Traken) para rota."""
from __future__ import annotations

import re
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Optional

from cep_routes import _fetch_brasilapi, _fetch_viacep
from geocode_utils import normalize_cep

CEP_PREFETCH_WORKERS = 12
# Timeout curto só no import em lote (o GET /cep da API usa o default da rota).
CEP_IMPORT_TIMEOUT_SEC = 3

_CEP_RE = re.compile(r"(\d{5}-?\d{3})\s*$")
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
_CEP_CACHE_LOCK = threading.Lock()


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


def consultar_cep(
    cep: str,
    *,
    timeout: Optional[float] = None,
    fallback_brasilapi: bool = True,
) -> Optional[Dict[str, str]]:
    """Consulta CEP com cache em memória (ViaCEP → BrasilAPI opcional)."""
    digits = normalize_cep(cep)
    if len(digits) != 8:
        return None
    with _CEP_CACHE_LOCK:
        if digits in _CEP_CACHE:
            return _CEP_CACHE[digits]

    data = _fetch_viacep(digits, timeout=timeout)
    fonte = "viacep"
    if data is None and fallback_brasilapi:
        data = _fetch_brasilapi(digits, timeout=timeout)
        fonte = "brasilapi"

    if not isinstance(data, dict):
        with _CEP_CACHE_LOCK:
            # Não sobrescrever sucesso de outra thread com None.
            existing = _CEP_CACHE.get(digits)
            if existing is not None:
                return existing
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
    with _CEP_CACHE_LOCK:
        # Outra thread pode ter preenchido no meio — preferir o que já está no cache.
        if digits in _CEP_CACHE and _CEP_CACHE[digits] is not None:
            return _CEP_CACHE[digits]
        _CEP_CACHE[digits] = out
        return out


def prefetch_ceps(
    ceps: Iterable[str],
    *,
    max_workers: int = CEP_PREFETCH_WORKERS,
    timeout: float = CEP_IMPORT_TIMEOUT_SEC,
    on_progress: Optional[Any] = None,
) -> int:
    """Consulta CEPs únicos em paralelo e preenche o cache. Retorna quantos foram buscados.

    on_progress(done, total) é opcional — usado para a barra não ficar parada no prefetch.
    """
    uniq = sorted({normalize_cep(c) for c in ceps if len(normalize_cep(c)) == 8})
    with _CEP_CACHE_LOCK:
        pending = [c for c in uniq if c not in _CEP_CACHE]
    if not pending:
        return 0
    workers = max(1, min(int(max_workers or CEP_PREFETCH_WORKERS), len(pending)))
    total_pending = len(pending)
    done_count = 0
    done_lock = threading.Lock()

    def _one(cep: str) -> None:
        nonlocal done_count
        # Import: só ViaCEP (sem BrasilAPI) para falhar rápido.
        consultar_cep(cep, timeout=timeout, fallback_brasilapi=False)
        if on_progress:
            with done_lock:
                done_count += 1
                cur = done_count
            on_progress(cur, total_pending)

    if on_progress:
        on_progress(0, total_pending)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_one, cep) for cep in pending]
        for fut in as_completed(futures):
            try:
                fut.result()
            except Exception:  # noqa: BLE001 — cache já trata falha por CEP
                pass
    return len(pending)


def clear_cep_cache() -> None:
    """Limpa cache em memória (testes)."""
    with _CEP_CACHE_LOCK:
        _CEP_CACHE.clear()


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
    # pega a última ocorrência no original (case-insensitive)
    last = None
    for m in re.finditer(re.escape(suffix), text, flags=re.I):
        last = m
    if last is None:
        # fallback: corta pelo índice normalizado (pode falhar com acentos)
        return text[:idx].rstrip(" ,.-"), True
    return text[: last.start()].rstrip(" ,.-"), True


_PARTICULAS_CIDADE = {"do", "da", "de", "dos", "das", "e"}
_PREFIXOS_CIDADE = {
    "sao",
    "santo",
    "santa",
    "porto",
    "belo",
    "rio",
    "nova",
    "novo",
    "campo",
    "feira",
    "passo",
    "montes",
}
_SUFIXOS_CIDADE_2 = {
    "paulo",
    "janeiro",
    "horizonte",
    "preto",
    "claro",
    "grande",
    "velho",
    "alegre",
    "cruz",
    "vista",
    "andre",
    "bernardo",
    "goncalo",
    "luis",
    "luiz",
    "campos",
}


def _cidade_token_count(tokens: list[str]) -> int:
    """Quantos tokens finais formam a cidade (heurística BR)."""
    n = len(tokens)
    if n <= 1:
        return n
    last = _norm(tokens[-1])
    prev = _norm(tokens[-2])

    # São José do Rio Preto (5 tokens)
    if (
        n >= 5
        and last == "preto"
        and prev == "rio"
        and _norm(tokens[-3]) == "do"
        and _norm(tokens[-4]) == "jose"
        and _norm(tokens[-5]) in {"sao", "santo"}
    ):
        return 5

    # São José dos Campos (4: São José dos Campos)
    if n >= 4 and prev in _PARTICULAS_CIDADE:
        t3 = _norm(tokens[-3])
        t4 = _norm(tokens[-4])
        if t3 in {"jose", "joao"} and t4 in {"sao", "santo"}:
            return 4

    # São Bernardo do Campo
    if (
        n >= 4
        and last == "campo"
        and prev in _PARTICULAS_CIDADE
        and _norm(tokens[-3]) == "bernardo"
        and _norm(tokens[-4]) in {"sao", "santo"}
    ):
        return 4

    # Rio de Janeiro / Poços de Caldas (3) — não engolir o bairro anterior
    if n >= 3 and prev in _PARTICULAS_CIDADE:
        return 3

    # São Paulo / Belo Horizonte / …
    if prev in _PREFIXOS_CIDADE or last in _SUFIXOS_CIDADE_2:
        return 2

    return 1


def _guess_bairro_cidade(resto: str) -> tuple[str, str]:
    """Heurística LogManager: '... Bairro Cidade' no trecho após o número.

    Fallback quando ViaCEP falha. Com consultar=True + prefetch, o CEP prevalece.
    """
    tokens = [t.rstrip(".,;") for t in re.split(r"\s+", (resto or "").strip()) if t]
    if not tokens:
        return "", ""
    if len(tokens) == 1:
        # Ambíguo: preferimos cidade vazia para forçar CEP se necessário.
        return tokens[0], ""

    cidade_n = _cidade_token_count(tokens)
    cidade = " ".join(tokens[-cidade_n:]).strip()
    bairro = " ".join(tokens[:-cidade_n]).strip()
    return bairro, cidade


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
    else:
        # LogManager: cidade no final do trecho — extrai antes do complemento.
        bairro_g, cidade_g = _guess_bairro_cidade(text)
        if cidade_g:
            cidade = cidade_g
            text_sem_cidade = bairro_g

    if bairro:
        bairro_n = _norm(bairro)
        rest_n = _norm(text_sem_cidade)
        if bairro_n and bairro_n in rest_n:
            before, _ = _cut_suffix_ci(text_sem_cidade, bairro)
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
        lower = _norm(text_sem_cidade)
        split_at = -1
        for hint in _COMPL_HINTS:
            idx = lower.find(hint)
            if idx >= 0 and (split_at < 0 or idx < split_at):
                split_at = idx
        if split_at > 0:
            bairro = text_sem_cidade[:split_at].rstrip(" ,.-")
            complemento = text_sem_cidade[split_at:].strip(" ,.-")
        elif split_at == 0:
            tokens = text_sem_cidade.split()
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


def _marcar_completo(out: EnderecoSeparado) -> None:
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
    out.erros = [e for e in out.erros if not str(e).startswith("Endereço incompleto")]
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


def _aplicar_info_cep(out: EnderecoSeparado, info: Dict[str, str], *, resto: str, sem_uf: str) -> None:
    cidade_cep = info.get("localidade") or ""
    bairro_cep = info.get("bairro") or ""
    logradouro_cep = info.get("logradouro") or ""
    out.fonte_cep = info.get("fonte")
    if not out.estado and info.get("uf"):
        out.estado = info["uf"]
    if not out.rua and logradouro_cep:
        out.rua = logradouro_cep
    complemento, bairro, cidade = _separar_bairro_cidade_complemento(
        resto, cidade_cep=cidade_cep, bairro_cep=bairro_cep
    )
    out.complemento = complemento
    out.bairro = bairro
    out.cidade = cidade or cidade_cep
    if not out.cidade and not out.numero and sem_uf:
        out.cidade = sem_uf


def extrair_cep_do_texto(texto: str) -> str:
    """CEP normalizado (8 dígitos) ou string vazia."""
    cep, _ = _extrair_cep(re.sub(r"\s+", " ", (texto or "").strip()))
    return cep if len(cep) == 8 else ""


def _cidade_ambigua_para_cep(end: EnderecoSeparado) -> bool:
    """Completo pela heurística, mas cidade parece fragmento (ex.: Vila + Nova)."""
    cidade_toks = [t for t in (end.cidade or "").split() if t]
    if len(cidade_toks) != 1:
        return False
    c = _norm(cidade_toks[0])
    # Prefixo/sufixo típico de cidade composta BR — sozinho é suspeito.
    return c in _SUFIXOS_CIDADE_2 or c in _PREFIXOS_CIDADE


def endereco_precisa_cep(end: EnderecoSeparado) -> bool:
    """True quando vale consultar ViaCEP (incompleto ou cidade ambígua)."""
    if len(normalize_cep(end.cep)) != 8:
        return False
    if not end.completo:
        return True
    return _cidade_ambigua_para_cep(end)


def separar_endereco(texto: str, *, consultar: bool = True) -> EnderecoSeparado:
    """Separa endereço em linha única no padrão LogManager.

    Com consultar=True: ViaCEP se incompleto ou cidade ambígua (híbrido).
    Prefetch no import aquece o cache desses CEPs. GET /cep da API não usa este caminho.
    """
    out = EnderecoSeparado()
    raw = re.sub(r"\s+", " ", (texto or "").strip())
    if not raw:
        out.erros.append("Endereço vazio.")
        return out

    cep, sem_cep = _extrair_cep(raw)
    out.cep = f"{cep[:5]}-{cep[5:]}" if len(cep) == 8 else cep

    uf, sem_uf = _extrair_uf(sem_cep)
    out.estado = uf

    rua, numero, resto = _extrair_numero(sem_uf)
    out.rua = rua
    out.numero = numero

    complemento, bairro, cidade = _separar_bairro_cidade_complemento(resto)
    out.complemento = complemento
    out.bairro = bairro
    out.cidade = cidade

    if not out.cidade and not numero and sem_uf:
        out.cidade = sem_uf

    _marcar_completo(out)

    # Híbrido: HTTP se incompleto ou cidade ambígua (cache hit após prefetch).
    if consultar and endereco_precisa_cep(out):
        info = consultar_cep(
            cep, timeout=CEP_IMPORT_TIMEOUT_SEC, fallback_brasilapi=False
        )
        if info:
            _aplicar_info_cep(out, info, resto=resto, sem_uf=sem_uf)
            _marcar_completo(out)

    return out
