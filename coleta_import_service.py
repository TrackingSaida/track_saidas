"""Importação de coletas via CSV/Excel (LogManager, Traken e similares).

Fluxo: upload → preview (sem gravar) → confirmar → geocode em lotes.
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from fastapi import HTTPException, UploadFile
from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from avulso_campos_service import (
    create_lote,
    persist_valores_para_saidas,
    resolve_campos_ativos,
    validate_campos_payload,
)
from codigo_normalizer import canonicalize_servico, normalize_codigo
from coleta_import_address import (
    EnderecoSeparado,
    endereco_precisa_cep,
    extrair_cep_do_texto,
    prefetch_ceps,
    separar_endereco,
)
from coleta_leituras_service import obter_totais_por_nome_base
from coleta_operacional_service import (
    agregar_leitura,
    buscar_base_por_nome_ou_id,
    exigir_modo,
    nome_operacional_base,
    resolver_base,
)
from geocode_utils import geocode_address_strict
from models import (
    AvulsoCampoConfig,
    BasePreco,
    Coleta,
    ColetaExecucao,
    Owner,
    OwnerCobrancaItem,
    Saida,
    SaidaDetail,
    SaidaHistorico,
    User,
)
from pedido_sincronizado import aguardando_coleta
from saidas_routes import _gerar_codigo_avulso, _normalizar_label_avulso

MAX_LINHAS = 2000
COLUNAS_USADAS = ("pacote", "endereco", "cliente")
ACAO_IMPORTAR = "importar"
ACAO_ADOTAR = "adotar"
ACAO_PULAR = "pular"
ACAO_ERRO = "erro"
ERRO_POTENCIAL_AVULSO = "potencial_avulso"
MOTIVO_POTENCIAL_AVULSO = (
    "Código não é Shopee nem Flex. Lance como avulso fora da importação."
)
ProgressCallback = Callable[[int, int], None]


def _norm_header(valor: Any) -> str:
    text = unicodedata.normalize("NFD", str(valor or "").strip().lower())
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    text = re.sub(r"\s+", " ", text)
    aliases = {
        "pacote": "pacote",
        "codigo": "pacote",
        "código": "pacote",
        "endereco": "endereco",
        "endereço": "endereco",
        "cliente": "cliente",
        "destinatario": "cliente",
        "destinatário": "cliente",
    }
    return aliases.get(text, text)


def _decimal(v: Any) -> Decimal:
    try:
        return Decimal(str(v or 0))
    except Exception:
        return Decimal("0")


def _servico_key(servico: str) -> str:
    s = canonicalize_servico(servico).strip().lower()
    if "shopee" in s:
        return "shopee"
    if "mercado" in s or "flex" in s:
        return "mercado_livre"
    return "avulso"


def _servico_label(key: str) -> str:
    if key == "mercado_livre":
        return "Mercado Livre"
    if key == "shopee":
        return "shopee"
    return "avulso"


def _servico_exibicao(key: str, saida_servico: Any = None) -> str:
    """Label canônico para UI (lista/remoção após import)."""
    raw = str(saida_servico or "").strip()
    low = raw.lower()
    if "shopee" in low or key == "shopee":
        return "Shopee"
    if "mercado" in low or "flex" in low or low == "ml" or key == "mercado_livre":
        return "Mercado Livre"
    return "Avulso"


def _cell_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _mapear_cabecalhos(headers: Sequence[Any]) -> Dict[str, int]:
    mapping: Dict[str, int] = {}
    for idx, raw in enumerate(headers):
        key = _norm_header(raw)
        if key in COLUNAS_USADAS and key not in mapping:
            mapping[key] = idx
    faltando = [c for c in ("pacote",) if c not in mapping]
    if faltando:
        raise HTTPException(
            status_code=400,
            detail="Arquivo sem a coluna obrigatória Pacote.",
        )
    return mapping


def ler_linhas_arquivo(
    content: bytes, filename: str = ""
) -> Tuple[List[Dict[str, str]], int]:
    """Lê CSV ou XLSX.

    Retorna (linhas úteis, quantidade de linhas ignoradas por vazias / sem campos).
    """
    if not content:
        raise HTTPException(status_code=400, detail="Arquivo vazio.")
    name = (filename or "").lower()
    if name.endswith(".csv") or (not name.endswith(".xlsx") and b"," in content[:200]):
        return _ler_csv(content)
    if name.endswith(".xlsx") or name.endswith(".xls") or content[:2] == b"PK":
        return _ler_xlsx(content)
    # tenta CSV; se falhar, XLSX
    try:
        return _ler_csv(content)
    except HTTPException:
        return _ler_xlsx(content)


def _ler_csv(content: bytes) -> Tuple[List[Dict[str, str]], int]:
    text = None
    for enc in ("utf-8-sig", "utf-8", "latin-1", "cp1252"):
        try:
            text = content.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise HTTPException(status_code=400, detail="Não foi possível ler o CSV.")

    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        # Cópia: nunca mutar csv.excel (dialeto global do processo).
        dialect = csv.excel()
        if sample.count(";") > sample.count(","):
            dialect.delimiter = ";"

    reader = csv.reader(io.StringIO(text), dialect)
    try:
        header = next(reader)
    except StopIteration:
        raise HTTPException(status_code=400, detail="Arquivo sem linhas.") from None
    mapping = _mapear_cabecalhos(header)
    out: List[Dict[str, str]] = []
    ignoradas = 0
    for row in reader:
        if not row or all(not str(c or "").strip() for c in row):
            ignoradas += 1
            continue
        item = {
            "pacote": _cell_str(row[mapping["pacote"]]) if mapping["pacote"] < len(row) else "",
            "endereco": _cell_str(row[mapping["endereco"]]) if "endereco" in mapping and mapping["endereco"] < len(row) else "",
            "cliente": _cell_str(row[mapping["cliente"]]) if "cliente" in mapping and mapping["cliente"] < len(row) else "",
        }
        if not item["pacote"] and not item["endereco"] and not item["cliente"]:
            ignoradas += 1
            continue
        out.append(item)
        if len(out) > MAX_LINHAS:
            raise HTTPException(
                status_code=400,
                detail=f"Arquivo excede o limite de {MAX_LINHAS} linhas.",
            )
    if not out:
        raise HTTPException(status_code=400, detail="Arquivo sem pacotes para importar.")
    return out, ignoradas


def _ler_xlsx(content: bytes) -> Tuple[List[Dict[str, str]], int]:
    try:
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail="Arquivo inválido. Envie um CSV ou planilha .xlsx.",
        ) from exc
    ws = wb.active
    rows_iter = ws.iter_rows(values_only=True)
    try:
        header = next(rows_iter)
    except StopIteration:
        raise HTTPException(status_code=400, detail="Arquivo sem linhas.") from None
    mapping = _mapear_cabecalhos(header or [])
    out: List[Dict[str, str]] = []
    ignoradas = 0
    for row in rows_iter:
        if not row or all(c is None or str(c).strip() == "" for c in row):
            ignoradas += 1
            continue
        item = {
            "pacote": _cell_str(row[mapping["pacote"]]) if mapping["pacote"] < len(row) else "",
            "endereco": _cell_str(row[mapping["endereco"]]) if "endereco" in mapping and mapping["endereco"] < len(row) else "",
            "cliente": _cell_str(row[mapping["cliente"]]) if "cliente" in mapping and mapping["cliente"] < len(row) else "",
        }
        if not item["pacote"] and not item["endereco"] and not item["cliente"]:
            ignoradas += 1
            continue
        out.append(item)
        if len(out) > MAX_LINHAS:
            raise HTTPException(
                status_code=400,
                detail=f"Arquivo excede o limite de {MAX_LINHAS} linhas.",
            )
    if not out:
        raise HTTPException(status_code=400, detail="Arquivo sem pacotes para importar.")
    return out, ignoradas


def _match_campo_avulso(cfg: AvulsoCampoConfig) -> Optional[str]:
    """Mapeia config de avulso → fonte: pacote|cliente|cep|endereco."""
    chave = _norm_header(getattr(cfg, "chave", "") or "")
    label = _norm_header(getattr(cfg, "label", "") or "")
    tipo = (getattr(cfg, "tipo", "") or "").strip().lower()
    blob = f"{chave} {label}"

    if tipo == "cep" or "cep" in blob:
        return "cep"
    if any(tok in blob for tok in ("pacote", "codigo", "código", "planilha", "rastreio")):
        return "pacote"
    if any(tok in blob for tok in ("cliente", "destinat", "nome", "comprador")):
        return "cliente"
    if "endereco" in blob or "endereço" in blob:
        return "endereco"
    return None


def _montar_campos_avulso(
    campos_cfg: Sequence[AvulsoCampoConfig],
    *,
    pacote: str,
    cliente: str,
    endereco: str,
    cep: str,
) -> Tuple[Dict[str, str], Optional[str]]:
    """Preenche campos avulso. Retorna (valores brutos por chave, erro)."""
    if not campos_cfg:
        return {}, "Configure os campos de identificação do avulso antes de importar códigos desconhecidos."

    fontes = {
        "pacote": pacote,
        "cliente": cliente,
        "endereco": endereco,
        "cep": cep,
    }
    mapeados = 0
    valores: Dict[str, str] = {}
    for cfg in campos_cfg:
        fonte = _match_campo_avulso(cfg)
        if not fonte:
            continue
        mapeados += 1
        val = (fontes.get(fonte) or "").strip()
        if val:
            valores[cfg.chave] = val

    if mapeados == 0 or "pacote" not in {
        _match_campo_avulso(c) for c in campos_cfg if _match_campo_avulso(c)
    }:
        # precisa de pelo menos um campo que receba o pacote
        tem_pacote = any(_match_campo_avulso(c) == "pacote" for c in campos_cfg)
        if not tem_pacote:
            return {}, (
                "Nenhum campo de avulso recebe o pacote da planilha. "
                "Cadastre um campo como “Pacotes (planilha)” na coleta."
            )

    try:
        norm = validate_campos_payload(campos_cfg, valores)
    except HTTPException as exc:
        detail = exc.detail
        if isinstance(detail, dict):
            msg = detail.get("message") or "Campos obrigatórios do avulso incompletos."
            falt = detail.get("faltantes") or []
            if falt:
                msg = f"{msg} Faltam: {', '.join(falt)}."
            return {}, str(msg)
        return {}, str(detail)
    return norm, None


def classificar_pacote(pacote_raw: str) -> Tuple[Optional[str], Optional[str], str]:
    """
    Retorna (codigo_lookup, servico_key, codigo_exibicao).

    Shopee/Flex usam o código normalizado (lookup + possível adoção).
    Demais (RTE, AVULSO-*, telefone, desconhecido) retornam key=avulso;
    classificar_linhas marca esses como erro potencial_avulso (não grava via planilha).
    """
    raw = (pacote_raw or "").strip()
    if not raw:
        return None, None, ""
    from codigo_normalizer import _is_codigo_avulso_gerado, _is_codigo_rte

    codigo, servico, _ = normalize_codigo(raw, strict_qr=False)
    if codigo and servico:
        key = _servico_key(servico)
        if key in ("shopee", "mercado_livre"):
            return codigo, key, codigo
        if key == "avulso":
            return codigo, "avulso", codigo
        if _is_codigo_rte(codigo) or _is_codigo_avulso_gerado(codigo):
            return codigo, "avulso", codigo
    return None, "avulso", raw.upper()


def _status_adotavel(status: Optional[str]) -> bool:
    st = (status or "").strip()
    if st.upper() == "ETIQUETADO":
        return True
    return aguardando_coleta(st)


def _status_ja_coletado(status: Optional[str]) -> bool:
    st = (status or "").strip().lower().replace(" ", "_")
    if not st:
        return False
    if st == "cancelado":
        return False
    if st in {"etiquetado", "aguardando_coleta"}:
        return False
    return True


def classificar_linhas(
    db: Session,
    *,
    sub_base: str,
    base_nome: str,
    linhas: Sequence[Dict[str, str]],
    consultar_cep: bool = True,
    on_progress: Optional[ProgressCallback] = None,
) -> Dict[str, Any]:
    base_key = (base_nome or "").strip().upper()
    total = len(linhas)
    cep_offset = 0
    bar_total = max(total, 1)

    def _progress(done: int) -> None:
        if on_progress:
            on_progress(min(int(done), bar_total), bar_total)

    # Prefetch paralelo só dos CEPs incompletos (marketplace) — híbrido.
    # Barra = CEPs pendentes + linhas (prefetch não deixa a UI em 0% parado).
    if consultar_cep:
        ceps_incompletos: List[str] = []
        for raw in linhas:
            pacote = (raw.get("pacote") or "").strip()
            endereco = (raw.get("endereco") or "").strip()
            if not pacote or not endereco:
                continue
            _, serv_key, _ = classificar_pacote(pacote)
            if serv_key not in ("shopee", "mercado_livre"):
                continue
            end_local = separar_endereco(endereco, consultar=False)
            if endereco_precisa_cep(end_local):
                cep = extrair_cep_do_texto(endereco)
                if cep:
                    ceps_incompletos.append(cep)
        if ceps_incompletos:

            def _on_cep_progress(done: int, cep_total: int) -> None:
                nonlocal bar_total
                bar_total = max(cep_total + total, 1)
                _progress(done)

            pending = prefetch_ceps(ceps_incompletos, on_progress=_on_cep_progress) or 0
            cep_offset = int(pending)
            bar_total = max(cep_offset + total, 1)

    # 1ª passada: só Shopee/Flex importam; demais → erro potencial_avulso (sem CEP).
    preview_rows: List[Dict[str, Any]] = []
    codigos_lookup: List[str] = []
    seen_file: Dict[str, int] = {}

    for i, raw in enumerate(linhas):
        idx = i + 2  # linha 1 = header
        pacote = (raw.get("pacote") or "").strip()
        endereco = (raw.get("endereco") or "").strip()
        cliente = (raw.get("cliente") or "").strip()
        row: Dict[str, Any] = {
            "linha": idx,
            "pacote": pacote,
            "cliente": cliente or None,
            "endereco_raw": endereco or None,
            "acao": ACAO_ERRO,
            "motivo": None,
            "erro_tipo": None,
            "servico": None,
            "servico_key": None,
            "codigo": None,
            "codigo_exibicao": pacote or None,
            "endereco": None,
            "campos_avulso": None,
        }
        line_done = cep_offset + i + 1
        if not pacote:
            row["motivo"] = "Pacote vazio."
            preview_rows.append(row)
            if (i + 1) % 10 == 0:
                _progress(line_done)
            continue

        codigo, serv_key, codigo_exib = classificar_pacote(pacote)
        row["codigo_exibicao"] = codigo_exib
        row["servico_key"] = serv_key
        row["servico"] = (
            "Shopee" if serv_key == "shopee" else ("Flex" if serv_key == "mercado_livre" else "Avulso")
        )

        if serv_key not in ("shopee", "mercado_livre"):
            row["acao"] = ACAO_ERRO
            row["erro_tipo"] = ERRO_POTENCIAL_AVULSO
            row["motivo"] = MOTIVO_POTENCIAL_AVULSO
            row["codigo"] = codigo
            preview_rows.append(row)
            if (i + 1) % 10 == 0:
                _progress(line_done)
            continue

        dedupe_key = codigo.upper() if codigo else f"MKT::{codigo_exib}".upper()
        if dedupe_key in seen_file:
            row["acao"] = ACAO_PULAR
            row["motivo"] = f"Repetido no arquivo (linha {seen_file[dedupe_key]})."
            preview_rows.append(row)
            if (i + 1) % 10 == 0:
                _progress(line_done)
            continue
        seen_file[dedupe_key] = idx

        # consultar=True: híbrido (ViaCEP só se incompleto; cache do prefetch seletivo).
        end = (
            separar_endereco(endereco, consultar=consultar_cep)
            if endereco
            else EnderecoSeparado()
        )
        row["endereco"] = end.as_dict() if endereco else None
        row["codigo"] = codigo
        if codigo:
            codigos_lookup.append(codigo)
        row["acao"] = ACAO_IMPORTAR
        preview_rows.append(row)
        if (i + 1) % 10 == 0:
            _progress(line_done)

    # lookup existentes
    existing_by_codigo: Dict[str, Saida] = {}
    uniq_codes = sorted({c for c in codigos_lookup if c})
    # Evita barra em 100% antes do lookup no banco.
    if total > 0:
        pre_lookup = cep_offset + (
            min(total, max(1, total - 1)) if uniq_codes else total
        )
        _progress(pre_lookup)
    if uniq_codes:
        for i in range(0, len(uniq_codes), 500):
            chunk = uniq_codes[i : i + 500]
            rows = db.scalars(
                select(Saida).where(Saida.sub_base == sub_base, Saida.codigo.in_(chunk))
            ).all()
            for s in rows:
                existing_by_codigo[str(s.codigo)] = s

    for row in preview_rows:
        if row["acao"] != ACAO_IMPORTAR:
            continue
        codigo = row.get("codigo")
        if not codigo:
            continue
        saida = existing_by_codigo.get(codigo)
        if not saida:
            continue
        st = (saida.status or "").strip()
        if st.lower() == "cancelado":
            row["acao"] = ACAO_ERRO
            row["motivo"] = "Etiqueta cancelada. Não pode ser coletado."
            continue
        if _status_adotavel(st):
            if aguardando_coleta(st) and (saida.base or "").strip().upper() not in ("", base_key):
                row["acao"] = ACAO_PULAR
                row["motivo"] = f"Já aguarda coleta na base {(saida.base or '').strip() or '-'}."
                continue
            row["acao"] = ACAO_ADOTAR
            row["id_saida"] = int(saida.id_saida)
            row["motivo"] = f"Adota pedido existente ({st})."
            continue
        if _status_ja_coletado(st):
            row["acao"] = ACAO_PULAR
            outra = (saida.base or "").strip()
            if outra and outra.upper() != base_key:
                row["motivo"] = f"Já coletado na base {outra}."
            else:
                row["motivo"] = "Já coletado no Rotevo."
            continue

    importaveis = [r for r in preview_rows if r["acao"] in (ACAO_IMPORTAR, ACAO_ADOTAR)]
    contagem = {"shopee": 0, "mercado_livre": 0, "avulso": 0}
    for r in importaveis:
        key = r.get("servico_key") or "avulso"
        contagem[key] = contagem.get(key, 0) + 1

    erros_potencial_avulso = [
        {
            "linha": r.get("linha"),
            "pacote": r.get("pacote") or r.get("codigo_exibicao") or "",
            "motivo": r.get("motivo") or MOTIVO_POTENCIAL_AVULSO,
        }
        for r in preview_rows
        if r.get("erro_tipo") == ERRO_POTENCIAL_AVULSO
    ]

    enderecos_completos = sum(
        1 for r in importaveis if (r.get("endereco") or {}).get("completo")
    )
    enderecos_incompletos = sum(
        1
        for r in importaveis
        if r.get("endereco_raw") and not (r.get("endereco") or {}).get("completo")
    )

    _progress(bar_total)

    return {
        "total_linhas": len(preview_rows),
        "linhas_ignoradas_vazias": 0,
        "total_importar": len(importaveis),
        "total_flex": contagem["mercado_livre"],
        "total_shopee": contagem["shopee"],
        "total_avulso": contagem["avulso"],
        "total_pular": sum(1 for r in preview_rows if r["acao"] == ACAO_PULAR),
        "total_erro": sum(1 for r in preview_rows if r["acao"] == ACAO_ERRO),
        "total_erro_potencial_avulso": len(erros_potencial_avulso),
        "erros_potencial_avulso": erros_potencial_avulso,
        "enderecos_completos": enderecos_completos,
        "enderecos_incompletos": enderecos_incompletos,
        "linhas": preview_rows,
    }


def preview_importacao(
    db: Session,
    *,
    sub_base: str,
    base_nome: str,
    content: bytes,
    filename: str = "",
    on_progress: Optional[ProgressCallback] = None,
) -> Dict[str, Any]:
    linhas, ignoradas_vazias = ler_linhas_arquivo(content, filename)
    if on_progress:
        on_progress(0, len(linhas))
    result = classificar_linhas(
        db,
        sub_base=sub_base,
        base_nome=base_nome,
        linhas=linhas,
        consultar_cep=True,
        on_progress=on_progress,
    )
    result["base"] = (base_nome or "").strip()
    result["linhas_ignoradas_vazias"] = int(ignoradas_vazias)
    return result


def _timestamp_na_data(data_operacao: date) -> datetime:
    agora = datetime.now()
    return datetime.combine(data_operacao, agora.time().replace(microsecond=0))


def _criar_ou_atualizar_detail(
    db: Session,
    *,
    id_saida: int,
    cliente: Optional[str],
    endereco: Optional[Dict[str, Any]],
) -> None:
    detail = db.scalar(select(SaidaDetail).where(SaidaDetail.id_saida == int(id_saida)).limit(1))
    end = endereco or {}
    if detail is None:
        detail = SaidaDetail(
            id_saida=int(id_saida),
            status="coletado",
            tentativa=1,
        )
        db.add(detail)
    else:
        # Alinha detail à saída coletada. Não mexe em status de entrega/rota.
        st_saida = db.get(Saida, int(id_saida))
        if st_saida and (st_saida.status or "").strip().lower() == "coletado":
            st_detail = (detail.status or "").strip().lower().replace(" ", "_")
            if st_detail in (
                "",
                "em_rota",
                "em rota",
                "aguardando_coleta",
                "aguardando coleta",
            ):
                detail.status = "coletado"

    if cliente:
        detail.dest_nome = cliente[:500]
    if end:
        if end.get("rua"):
            detail.dest_rua = str(end["rua"])[:500]
        if end.get("numero"):
            detail.dest_numero = str(end["numero"])[:80]
        if end.get("complemento"):
            detail.dest_complemento = str(end["complemento"])[:200]
        if end.get("bairro"):
            detail.dest_bairro = str(end["bairro"])[:200]
        if end.get("cidade"):
            detail.dest_cidade = str(end["cidade"])[:200]
        if end.get("estado"):
            detail.dest_estado = str(end["estado"])[:2].upper()
        if end.get("cep"):
            detail.dest_cep = str(end["cep"])[:20]
        if end.get("endereco_formatado"):
            detail.endereco_formatado = str(end["endereco_formatado"])[:1000]
        detail.endereco_origem = "planilha"
    db.add(detail)


def confirmar_importacao(
    db: Session,
    *,
    current_user: User,
    sub_base: str,
    base_nome: str,
    data_operacao: date,
    linhas: Sequence[Dict[str, Any]],
    on_progress: Optional[ProgressCallback] = None,
) -> Dict[str, Any]:
    def _progress(done: int, total: int) -> None:
        if on_progress:
            on_progress(int(done), int(total))

    exigir_modo(db, sub_base, "codigo")
    base = (base_nome or "").strip()
    if not base:
        raise HTTPException(400, "Base obrigatória.")
    if len(linhas) > MAX_LINHAS:
        raise HTTPException(
            400,
            f"Limite de {MAX_LINHAS} linhas por importação. Envie um arquivo menor.",
        )

    precos = buscar_base_por_nome_ou_id(db, sub_base, base)
    if not precos:
        raise HTTPException(404, f"Tabela de preços não encontrada para a base {base}.")
    base = nome_operacional_base(precos)
    p_shopee = _decimal(precos.shopee)
    p_ml = _decimal(precos.ml)
    p_avulso = _decimal(precos.avulso)

    owner = db.scalar(select(Owner).where(Owner.sub_base == sub_base))
    valor_cobranca = _decimal(getattr(owner, "valor", 0)) if owner else Decimal("0")

    campos_cfg = resolve_campos_ativos(db, sub_base=sub_base, contexto="COLETA_AVULSO")
    username = getattr(current_user, "username", None)
    user_id = getattr(current_user, "id", None)

    # Reclassifica a partir do payload confirmado (não confiar cegamente na ação do client).
    # Sem ViaCEP aqui: preview já enriqueceu; reaproveita endereco do client quando vier completo.
    end_por_pacote: Dict[str, Dict[str, Any]] = {}
    raw_linhas = []
    for r in linhas:
        pacote = str(r.get("pacote") or r.get("codigo_exibicao") or "").strip()
        if not pacote:
            continue
        end_client = r.get("endereco") if isinstance(r.get("endereco"), dict) else None
        if end_client:
            end_por_pacote[pacote.upper()] = end_client
        raw_linhas.append(
            {
                "pacote": pacote,
                "endereco": str(
                    r.get("endereco_raw")
                    or (end_client or {}).get("endereco_formatado")
                    or ""
                ).strip(),
                "cliente": str(r.get("cliente") or "").strip(),
            }
        )
    n_in = max(len(raw_linhas), 1)
    # Reserva metade do progresso para classificar e metade para gravar (evita % cair).
    estimated_total = n_in * 2
    _progress(0, estimated_total)

    def _on_classify(done: int, total: int) -> None:
        _progress(min(done, n_in), estimated_total)

    classified = classificar_linhas(
        db,
        sub_base=sub_base,
        base_nome=base,
        linhas=raw_linhas,
        consultar_cep=False,
        on_progress=_on_classify,
    )
    for row in classified["linhas"]:
        pacote_key = str(row.get("pacote") or "").strip().upper()
        end_client = end_por_pacote.get(pacote_key)
        if not end_client:
            continue
        if end_client.get("completo") or not (row.get("endereco") or {}).get("completo"):
            row["endereco"] = end_client
    a_gravar = [r for r in classified["linhas"] if r["acao"] in (ACAO_IMPORTAR, ACAO_ADOTAR)]

    count = {"shopee": 0, "mercado_livre": 0, "avulso": 0}
    created = 0
    adopted = 0
    id_saidas: List[int] = []
    itens_gravados: List[Dict[str, Any]] = []
    geocode_ids: List[int] = []
    avulso_ids: List[int] = []
    avulso_valores_por_saida: Dict[int, Dict[str, str]] = {}

    n_write = len(a_gravar)
    overall_total = max(estimated_total, n_in + max(n_write, 1))
    _progress(n_in, overall_total)

    if not a_gravar:
        totais = obter_totais_por_nome_base(
            db, sub_base=sub_base, base_nome=base, data_operacao=data_operacao
        )
        status_existente = "pendente"
        id_exec_existente = None
        try:
            base_ref = resolver_base(db, sub_base, nome=base)
            exec_existente = db.scalar(
                select(ColetaExecucao).where(
                    ColetaExecucao.sub_base == sub_base,
                    ColetaExecucao.base_id == int(base_ref.id_base),
                    ColetaExecucao.data_operacao == data_operacao,
                )
            )
            if exec_existente is not None:
                status_existente = (exec_existente.status or "pendente").strip() or "pendente"
                id_exec_existente = int(exec_existente.id_execucao)
        except HTTPException:
            pass
        _progress(overall_total, overall_total)
        return {
            "inseridos": 0,
            "adotados": 0,
            "pulados": classified["total_pular"],
            "erros": classified["total_erro"],
            "contagem": count,
            "totais": totais,
            "status_base": status_existente,
            "id_execucao": id_exec_existente,
            "id_saidas": [],
            "itens_gravados": [],
            "geocode_pendentes": [],
            "resumo_preview": {
                "total_flex": classified["total_flex"],
                "total_shopee": classified["total_shopee"],
                "total_avulso": classified["total_avulso"],
            },
        }

    coleta = Coleta(
        timestamp=_timestamp_na_data(data_operacao),
        sub_base=sub_base,
        base=base,
        username_entregador=username,
        shopee=0,
        mercado_livre=0,
        avulso=0,
        valor_total=Decimal("0.00"),
        origem="importacao_planilha",
    )
    db.add(coleta)
    db.flush()

    avulso_lote = None
    avulso_count = sum(
        1
        for r in a_gravar
        if r["servico_key"] == "avulso"
        and r["acao"] == ACAO_IMPORTAR
        and not r.get("codigo")
    )
    if avulso_count:
        avulso_lote = create_lote(
            db,
            sub_base=sub_base,
            origem="coleta",
            quantidade=avulso_count,
            criado_por=user_id,
            motivo_excepcional="importacao_planilha",
        )

    for write_idx, row in enumerate(a_gravar):
        serv_key = row["servico_key"] or "avulso"
        cliente = row.get("cliente")
        endereco = row.get("endereco")

        if row["acao"] == ACAO_ADOTAR:
            saida = db.get(Saida, int(row["id_saida"]))
            if saida is None:
                continue
            saida.status = "coletado"
            saida.id_coleta = coleta.id_coleta
            saida.base = base
            saida.data = data_operacao
            db.add(
                SaidaHistorico(
                    id_saida=saida.id_saida,
                    evento="criado_coleta",
                    status_novo="coletado",
                    user_id=user_id,
                )
            )
            db.add(
                OwnerCobrancaItem(
                    sub_base=sub_base,
                    id_coleta=coleta.id_coleta,
                    id_saida=saida.id_saida,
                    valor=valor_cobranca,
                )
            )
            _criar_ou_atualizar_detail(
                db, id_saida=int(saida.id_saida), cliente=cliente, endereco=endereco
            )
            count[serv_key] = count.get(serv_key, 0) + 1
            adopted += 1
            id_saidas.append(int(saida.id_saida))
            itens_gravados.append(
                {
                    "id_saida": int(saida.id_saida),
                    "codigo": str(saida.codigo or row.get("codigo") or "").strip(),
                    "servico": _servico_exibicao(serv_key, getattr(saida, "servico", None)),
                }
            )
            if endereco and (endereco.get("rua") or endereco.get("endereco_formatado")):
                geocode_ids.append(int(saida.id_saida))
            _progress(n_in + write_idx + 1, overall_total)
            continue

        # IMPORTAR novo
        if serv_key == "avulso" and not row.get("codigo"):
            label = _normalizar_label_avulso(base)
            codigo = _gerar_codigo_avulso(db, label)
            campos = row.get("campos_avulso") or {}
        else:
            codigo = row["codigo"]
            campos = row.get("campos_avulso") or {}

        saida = Saida(
            sub_base=sub_base,
            base=base,
            username=username,
            codigo=codigo,
            servico=_servico_label(serv_key),
            status="coletado",
            id_coleta=coleta.id_coleta,
            data=data_operacao,
            avulso_lote_id=(
                int(avulso_lote.id)
                if avulso_lote and serv_key == "avulso" and not row.get("codigo")
                else None
            ),
        )
        db.add(saida)
        db.flush()
        db.add(
            SaidaHistorico(
                id_saida=saida.id_saida,
                evento="criado_coleta",
                status_novo="coletado",
                user_id=user_id,
            )
        )
        db.add(
            OwnerCobrancaItem(
                sub_base=sub_base,
                id_coleta=coleta.id_coleta,
                id_saida=saida.id_saida,
                valor=valor_cobranca,
            )
        )
        _criar_ou_atualizar_detail(
            db, id_saida=int(saida.id_saida), cliente=cliente, endereco=endereco
        )
        if serv_key == "avulso" and campos:
            avulso_ids.append(int(saida.id_saida))
            avulso_valores_por_saida[int(saida.id_saida)] = campos

        count[serv_key] = count.get(serv_key, 0) + 1
        created += 1
        id_saidas.append(int(saida.id_saida))
        itens_gravados.append(
            {
                "id_saida": int(saida.id_saida),
                "codigo": str(codigo or "").strip(),
                "servico": _servico_exibicao(serv_key, getattr(saida, "servico", None)),
            }
        )
        if endereco and (endereco.get("rua") or endereco.get("endereco_formatado")):
            geocode_ids.append(int(saida.id_saida))
        _progress(n_in + write_idx + 1, overall_total)

    # persiste campos avulso (mesmo conjunto de valores por saída — pode variar por linha)
    if avulso_valores_por_saida and campos_cfg:
        for sid, vals in avulso_valores_por_saida.items():
            persist_valores_para_saidas(
                db, id_saidas=[sid], campos_cfg=campos_cfg, valores_norm=vals
            )

    coleta.shopee = count["shopee"]
    coleta.mercado_livre = count["mercado_livre"]
    coleta.avulso = count["avulso"]
    coleta.valor_total = (
        count["shopee"] * p_shopee
        + count["mercado_livre"] * p_ml
        + count["avulso"] * p_avulso
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    participante = agregar_leitura(
        db,
        current_user=current_user,
        coleta=coleta,
        base_nome=base,
        data_operacao=data_operacao,
    )

    # Lê status antes do commit (mesma sessão, sem round-trip extra).
    id_execucao = int(
        getattr(coleta, "execucao_id", None)
        or getattr(participante, "execucao_id", None)
        or 0
    ) or None
    status_base = "pendente"
    if id_execucao:
        execucao = db.get(ColetaExecucao, id_execucao)
        if execucao is not None:
            status_base = (execucao.status or "pendente").strip() or "pendente"
        elif (created + adopted) > 0:
            # Volume gravado nesta importação: seletor não deve ficar pendente.
            status_base = "coletado"

    db.commit()
    _progress(overall_total, overall_total)

    totais = obter_totais_por_nome_base(
        db, sub_base=sub_base, base_nome=base, data_operacao=data_operacao
    )

    return {
        "inseridos": created,
        "adotados": adopted,
        "pulados": classified["total_pular"],
        "erros": classified["total_erro"],
        "contagem": count,
        "totais": totais,
        "status_base": status_base,
        "id_execucao": id_execucao,
        "id_coleta": int(coleta.id_coleta),
        "id_saidas": id_saidas,
        "itens_gravados": itens_gravados,
        "geocode_pendentes": geocode_ids,
        "resumo_preview": {
            "total_flex": count["mercado_livre"],
            "total_shopee": count["shopee"],
            "total_avulso": count["avulso"],
            "total_importar": created + adopted,
        },
    }


def geocode_saidas_lote(
    db: Session,
    *,
    sub_base: str,
    id_saidas: Sequence[int],
) -> Dict[str, Any]:
    """Geocodifica detalhes das saídas importadas (lote pequeno)."""
    ids = [int(i) for i in id_saidas if i]
    if not ids:
        return {"processados": 0, "com_coordenada": 0, "falhas": 0, "itens": []}

    saidas = list(
        db.scalars(
            select(Saida).where(Saida.sub_base == sub_base, Saida.id_saida.in_(ids))
        ).all()
    )
    by_id = {int(s.id_saida): s for s in saidas}
    detalhes = list(
        db.scalars(select(SaidaDetail).where(SaidaDetail.id_saida.in_(list(by_id.keys())))).all()
    )
    detail_by = {int(d.id_saida): d for d in detalhes}

    ok = 0
    fail = 0
    itens: List[Dict[str, Any]] = []
    for sid in ids:
        if sid not in by_id:
            fail += 1
            itens.append({"id_saida": sid, "ok": False, "motivo": "Pacote não encontrado."})
            continue
        detail = detail_by.get(sid)
        if detail is None:
            fail += 1
            itens.append({"id_saida": sid, "ok": False, "motivo": "Sem endereço."})
            continue
        if detail.latitude is not None and detail.longitude is not None:
            ok += 1
            itens.append({"id_saida": sid, "ok": True, "ja_tinha": True})
            continue
        strict = geocode_address_strict(
            rua=detail.dest_rua,
            numero=detail.dest_numero,
            bairro=detail.dest_bairro,
            cidade=detail.dest_cidade,
            estado=detail.dest_estado,
            cep=detail.dest_cep,
            db=db,
        )
        if not strict:
            fail += 1
            itens.append({"id_saida": sid, "ok": False, "motivo": "Sem coordenada."})
            continue
        lat, lon, precision, source, score = strict
        detail.latitude = lat
        detail.longitude = lon
        detail.coord_precision = precision
        detail.geocode_source = source
        detail.geocode_score = score
        detail.geocoded_at = datetime.now()
        db.add(detail)
        ok += 1
        itens.append(
            {
                "id_saida": sid,
                "ok": True,
                "precision": precision,
                "source": source,
            }
        )
    db.commit()
    return {
        "processados": len(ids),
        "com_coordenada": ok,
        "falhas": fail,
        "itens": itens,
    }


async def read_upload(file: UploadFile) -> Tuple[bytes, str]:
    filename = file.filename or ""
    lower = filename.lower()
    if lower and not (lower.endswith(".csv") or lower.endswith(".xlsx") or lower.endswith(".xls")):
        raise HTTPException(status_code=400, detail="Envie um arquivo .csv ou .xlsx.")
    content = await file.read()
    return content, filename
