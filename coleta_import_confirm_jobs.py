"""Jobs em memória para confirmação assíncrona da importação de coleta.

Estado por processo (adequado a worker único). TTL evita vazamento.
Isolamento por user_id + sub_base.
Leituras do status sempre sob lock (snapshot) para evitar done sem result.
"""
from __future__ import annotations

import copy
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional

from db import SessionLocal
from coleta_import_service import confirmar_importacao
from models import User

JOB_TTL_SEC = 30 * 60


@dataclass
class ConfirmJob:
    job_id: str
    user_id: int
    sub_base: str
    base_nome: str
    status: str = "queued"  # queued|running|done|error
    done: int = 0
    total: int = 0
    message: Optional[str] = None
    result: Optional[Dict[str, Any]] = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)


_lock = threading.Lock()
_jobs: Dict[str, ConfirmJob] = {}


def _purge_expired_locked(now: Optional[float] = None) -> None:
    ts = now if now is not None else time.time()
    expired = [jid for jid, job in _jobs.items() if ts - job.updated_at > JOB_TTL_SEC]
    for jid in expired:
        _jobs.pop(jid, None)


def _snapshot_locked(job: ConfirmJob) -> Dict[str, Any]:
    """Cópia consistente sob lock — evita status=done sem result."""
    out: Dict[str, Any] = {
        "job_id": job.job_id,
        "status": job.status,
        "done": job.done,
        "total": job.total,
    }
    if job.message:
        out["message"] = job.message
    if job.status == "done":
        if job.result is None:
            out["status"] = "running"
        else:
            out["result"] = copy.deepcopy(job.result)
    return out


def _friendly_error_message(exc: BaseException) -> str:
    detail = getattr(exc, "detail", None)
    if isinstance(detail, str) and detail.strip():
        return detail.strip()
    if isinstance(detail, dict):
        msg = detail.get("message") or detail.get("detail")
        if isinstance(msg, str) and msg.strip():
            return msg.strip()
        return str(detail)
    text = str(exc or "").strip()
    if not text or text.lower() in {"network error", "timeout"}:
        return "Falha ao confirmar a importação. Tente novamente."
    return text


def _find_active_locked(
    *,
    user_id: int,
    sub_base: str,
    base_nome: str,
) -> Optional[ConfirmJob]:
    base = (base_nome or "").strip()
    for job in _jobs.values():
        if (
            int(job.user_id) == int(user_id)
            and job.sub_base == sub_base
            and (job.base_nome or "").strip() == base
            and job.status in ("queued", "running")
        ):
            return job
    return None


def create_confirm_job(
    *,
    user_id: int,
    sub_base: str,
    base_nome: str,
    data_operacao: date,
    linhas: List[Dict[str, Any]],
) -> str:
    """Cria job de confirmação. Se já houver um ativo para user+sub_base+base, reutiliza."""
    with _lock:
        _purge_expired_locked()
        existing = _find_active_locked(
            user_id=user_id, sub_base=sub_base, base_nome=base_nome
        )
        if existing is not None:
            return existing.job_id

        job_id = str(uuid.uuid4())
        job = ConfirmJob(
            job_id=job_id,
            user_id=int(user_id),
            sub_base=sub_base,
            base_nome=base_nome,
            total=max(len(linhas), 1),
        )
        _jobs[job_id] = job

    linhas_copy = copy.deepcopy(list(linhas or []))

    def _worker() -> None:
        with _lock:
            job.status = "running"
            job.updated_at = time.time()

        def on_progress(done: int, total: int) -> None:
            with _lock:
                # Progresso monotônico: evita barra regredir quando o total cresce.
                job.done = max(job.done, int(done))
                job.total = max(job.total, int(total), job.done)
                job.updated_at = time.time()

        thread_db = SessionLocal()
        try:
            user = thread_db.get(User, int(user_id))
            if user is None:
                raise RuntimeError("Usuário inválido.")
            result = confirmar_importacao(
                thread_db,
                current_user=user,
                sub_base=sub_base,
                base_nome=base_nome,
                data_operacao=data_operacao,
                linhas=linhas_copy,
                on_progress=on_progress,
            )
            with _lock:
                job.result = result
                job.done = max(job.done, job.total)
                job.status = "done"
                job.updated_at = time.time()
        except Exception as exc:  # noqa: BLE001 — propaga como status error no job
            try:
                thread_db.rollback()
            except Exception:  # noqa: BLE001
                pass
            with _lock:
                job.status = "error"
                job.message = _friendly_error_message(exc)
                job.updated_at = time.time()
        finally:
            thread_db.close()

    threading.Thread(target=_worker, name=f"coleta-import-confirm-{job_id[:8]}", daemon=True).start()
    return job_id


def snapshot_confirm_job(*, job_id: str, user_id: int, sub_base: str) -> Optional[Dict[str, Any]]:
    with _lock:
        _purge_expired_locked()
        job = _jobs.get(job_id)
        if not job:
            return None
        if int(job.user_id) != int(user_id) or job.sub_base != sub_base:
            return None
        return _snapshot_locked(job)


def get_confirm_job(*, job_id: str, user_id: int, sub_base: str) -> Optional[ConfirmJob]:
    with _lock:
        _purge_expired_locked()
        job = _jobs.get(job_id)
        if not job:
            return None
        if int(job.user_id) != int(user_id) or job.sub_base != sub_base:
            return None
        return job
