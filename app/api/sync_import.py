"""大文件异步导入 API（V7.1：方案 B）

流程：
  上传原始文件 → 流式落盘 + 秒回 job_id/task_id
  → Worker 后台分批导入 → SSE 推进度 / 状态查询 / 取消 / 重试

与旧 POST /api/sync/import（整体 JSON body，同步导入）并存：
旧接口保留给 CLI（sync_data.py / sync.sh）与第三方调用，网页端改用本模块。
"""
import asyncio
import json
import logging
import os

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_admin
from app.database import get_db, AutomationTask
from app.services import sync_import_service as sis
from app.models.sync_job import PHASE_DONE, PHASE_FAILED, PHASE_CANCELLED

logger = logging.getLogger("sync_import_api")
router = APIRouter(tags=["sync-import"])

# 上传文件大小上限（前端另有预检；nginx client_max_body_size 需同步放宽）
MAX_UPLOAD_BYTES = int(os.environ.get("SYNC_MAX_UPLOAD_MB", "200")) * 1024 * 1024

# 允许的扩展名/ MIME
_ALLOWED_SUFFIXES = (".json",)


def _check_upload(file: UploadFile):
    name = (file.filename or "").lower()
    if not name.endswith(_ALLOWED_SUFFIXES):
        raise HTTPException(status_code=400, detail="仅支持 .json 同步文件")
    if file.size and file.size > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"文件过大（{file.size / 1024 / 1024:.0f}MB），上限 {MAX_UPLOAD_BYTES // 1024 // 1024}MB",
        )


def _peek_meta(file_path: str):
    """上传后快速读取 version/mode 用于展示（失败不影响导入）。"""
    meta = {}
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            head = f.read(4096)
        # version/mode 在文件头部，尝试正则提取
        import re
        v = re.search(r'"version"\s*:\s*"([^"]+)"', head)
        m = re.search(r'"mode"\s*:\s*"([^"]+)"', head)
        if v:
            meta["source_version"] = v.group(1)
        if m:
            meta["source_mode"] = m.group(1)
    except Exception:
        pass
    return meta


@router.post("/sync/import/upload")
async def upload_import_file(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    admin=Depends(require_admin),
):
    """流式接收同步文件，落盘后创建异步导入任务，秒回 job_id/task_id。"""
    _check_upload(file)

    # UploadFile 内部为 SpooledTemporaryFile：小文件在内存、大文件自动落盘；
    # save_upload_stream 以 1MB 块拷贝，避免整文件进内存。
    saved = sis.save_upload_stream(file.file, file.filename or "import.json")
    if saved["file_size"] > MAX_UPLOAD_BYTES:
        try:
            os.remove(saved["file_path"])
        except OSError:
            pass
        raise HTTPException(
            status_code=413,
            detail=f"文件过大（{saved['file_size'] / 1024 / 1024:.0f}MB），上限 {MAX_UPLOAD_BYTES // 1024 // 1024}MB",
        )

    meta = _peek_meta(saved["file_path"])
    user_id = getattr(admin, "id", None)
    job = sis.create_import_job(
        db,
        file_path=saved["file_path"],
        file_size=saved["file_size"],
        filename=saved["safe_filename"],
        source_version=meta.get("source_version"),
        source_mode=meta.get("source_mode"),
        created_by_user_id=user_id,
    )
    return {
        "message": "文件已接收，导入任务已排队",
        "job_id": job.id,
        "task_id": job.task_id,
        "filename": job.filename,
        "file_size": job.file_size,
    }


@router.get("/sync/import/status/{task_id}")
def import_status(task_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    """查询导入进度（轮询备用 / SSE 不可用时的降级）。"""
    job = sis.get_job_by_task(db, task_id)
    if job is None:
        raise HTTPException(status_code=404, detail="导入任务不存在")
    task = db.query(AutomationTask).filter(AutomationTask.id == task_id).first()
    return sis.job_to_dict(job, task)


@router.get("/sync/import/job/{job_id}")
def import_job_status(job_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    """按 job_id 查询进度（上传响应返回的就是 job_id）。"""
    job = sis.get_job(db, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="导入任务不存在")
    task = db.query(AutomationTask).filter(AutomationTask.id == job.task_id).first() if job.task_id else None
    return sis.job_to_dict(job, task)


@router.get("/sync/import/stream/{job_id}")
async def import_stream(job_id: int, request: Request, db: Session = Depends(get_db),
                        admin=Depends(require_admin)):
    """SSE：推送导入进度，终态（done/failed/cancelled）发送 done 后关闭。"""
    job = sis.get_job(db, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="导入任务不存在")

    async def _stream():
        last_sig = None
        from app.core.database import SessionLocal
        try:
            while True:
                if await request.is_disconnected():
                    break
                s = SessionLocal()
                try:
                    j = sis.get_job(s, job_id)
                    if j is None:
                        break
                    task = None
                    if j.task_id:
                        task = s.query(AutomationTask).filter(AutomationTask.id == j.task_id).first()
                    payload = sis.job_to_dict(j, task)
                    # 仅在状态/进度变化时推送，减少流量
                    sig = (payload["phase"], payload["processed"], payload["progress_pct"], payload["status"])
                    if sig != last_sig:
                        last_sig = sig
                        yield f"event: progress\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    if j.phase in (PHASE_DONE, PHASE_FAILED, PHASE_CANCELLED):
                        yield f"event: done\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                        break
                finally:
                    s.close()
                await asyncio.sleep(0.8)
        except asyncio.CancelledError:
            pass

    return StreamingResponse(
        _stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/sync/import/cancel/{job_id}")
def import_cancel(job_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    """协作式取消：设置标志，Worker 在下一个批次间隙主动中止。"""
    job = sis.request_cancel(db, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="导入任务不存在")
    return {"message": "取消请求已提交", "job_id": job.id, "phase": job.phase}


@router.post("/sync/import/retry/{job_id}")
def import_retry(job_id: int, db: Session = Depends(get_db), admin=Depends(require_admin)):
    """失败/取消后重试：复用上传文件，幂等跳过已导入数据（断点续传）。"""
    uid = getattr(admin, "id", None)
    try:
        job = sis.retry_import(db, job_id, created_by_user_id=uid)
    except FileNotFoundError as e:
        raise HTTPException(status_code=410, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if job is None:
        raise HTTPException(status_code=404, detail="导入任务不存在")
    return {
        "message": "导入任务已重新排队", "job_id": job.id,
        "task_id": job.task_id, "phase": job.phase,
    }
