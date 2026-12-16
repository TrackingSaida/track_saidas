"""Jobs em memória para preview assíncrono da importação de coleta.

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
from typing import Any, Dict, Optional

from db import SessionLocal
from coleta_import_service import preview_importacao

JOB_TTL_SEC = 30 * 60


@dataclass
class PreviewJob:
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
_jobs: Dict[str, PreviewJob] = {}


def _purge_expired_locked(now: Optional[float] = None) -> None:
    ts = now if now is not None else time.time()
    expired = [jid for jid, job in _jobs.items() if ts - job.updated_at > JOB_TTL_SEC]
    for jid in expired:
        _jobs.pop(jid, None)


def _snapshot_locked(job: PreviewJob) -> Dict[str, Any]:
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
            # Ainda não anexou result: reporta running para o client continuar o poll.
            out["status"] = "running"
        else:
            out["result"] = copy.deepcopy(job.result)
    return out


def create_preview_job(
    *,
    user_id: int,
    sub_base: str,
    base_nome: str,
    content: bytes,
    filename: str,
) -> str:
    job_id = str(uuid.uuid4())
    job = PreviewJob(
        job_id=job_id,
        user_id=int(user_id),
        sub_base=sub_base,
        base_nome=base_nome,
    )
    with _lock:
        _purge_expired_locked()
        _jobs[job_id] = job

    def _worker() -> None:
        with _lock:
            job.status = "running"
            job.updated_at = time.time()

        def on_progress(done: int, total: int) -> None:
            with _lock:
                job.done = int(done)
                job.total = int(total)
                job.updated_at = time.time()

        thread_db = SessionLocal()
        try:
            result = preview_importacao(
                thread_db,
                sub_base=sub_base,
                base_nome=base_nome,
                content=content,
                filename=filename,
                on_progress=on_progress,
            )
            with _lock:
                # result antes de status=done no mesmo lock; snapshot nunca vê done sem result.
                job.result = result
                job.done = int(result.get("total_linhas") or job.done or 0)
                job.total = max(job.total, job.done)
                job.status = "done"
                job.updated_at = time.time()
        except Exception as exc:  # noqa: BLE001 — propaga como status error no job
            with _lock:
                job.status = "error"
                detail = getattr(exc, "detail", None)
                if isinstance(detail, str):
                    job.message = detail
                elif isinstance(detail, dict):
                    job.message = str(detail.get("message") or detail)
                else:
                    job.message = str(exc) or "Falha ao analisar o arquivo."
                job.updated_at = time.time()
        finally:
            thread_db.close()

    threading.Thread(target=_worker, name=f"coleta-import-preview-{job_id[:8]}", daemon=True).start()
    return job_id


def snapshot_preview_job(*, job_id: str, user_id: int, sub_base: str) -> Optional[Dict[str, Any]]:
    with _lock:
        _purge_expired_locked()
        job = _jobs.get(job_id)
        if not job:
            return None
        if int(job.user_id) != int(user_id) or job.sub_base != sub_base:
            return None
        return _snapshot_locked(job)


# Compatível com testes antigos
def get_preview_job(*, job_id: str, user_id: int, sub_base: str) -> Optional[PreviewJob]:
    with _lock:
        _purge_expired_locked()
        job = _jobs.get(job_id)
        if not job:
            return None
        if int(job.user_id) != int(user_id) or job.sub_base != sub_base:
            return None
        return job


def job_to_dict(job: PreviewJob) -> Dict[str, Any]:
    with _lock:
        return _snapshot_locked(job)
