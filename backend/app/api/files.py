"""文件接口：分片上传、断点续传、秒传校验与 Range 下载。

分片按偏移写入同一个 .part 文件，服务端只记录已上传下标；
因此分片乱序到达不会影响重组，重复上传同一分片也是幂等覆盖。
"""
# ══════════════════════════════════════════════════════════════════
# 【答辩讲解 · 文件分片与断点续传】
# 大文件切成片，分四步：
# 1. 初始化：客户端报文件大小和整个文件的指纹（sha256）；服务端先看有没有
#    已完成的相同文件，有就秒传；再看有没有未完成的同名同大小会话，有就续传，
#    并告诉你已经传了哪几片、还缺哪几片。
# 2. 传分片：按 index × chunk_size 定位，直接写进同一个 .part 文件；
#    服务端只记录已上传的下标，所以乱序到达没关系，重复传同一片是覆盖。
# 3. 查询状态：返回已传和缺失的分片，断点信息就在这条数据库记录里。
# 4. 合并：检查缺片 → 算整个文件的 sha256 校验 → 原子改名成正式文件。
# 下载用 HTTP Range，返回 206 和 Content-Range，不合法范围返回 416。
# ══════════════════════════════════════════════════════════════════
# ── 讲稿对应关系（答辩时按"讲稿第几页"找代码）─────────────────────
#   第 4 页 第1点 · 初始化（秒传 / 续传） → init_upload
#   第 4 页 第2点 · 传分片               → upload_chunk
#   第 4 页 第3点 · 查询状态             → file_meta
#   第 4 页 第4点 · 合并                 → complete_upload
#   第 4 页 · 下载（Range / 206 / 416）   → download
#   前端界面：frontend/traveler/src/components/FileUploadPanel.vue
# ────────────────────────────────────────────────────────────────
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.auth import ensure_owner, get_current_user
from app.common.config import settings
from app.common.db import get_db
from app.common.errors import NotFoundError, ValidationError
from app.common.rbac import require_permission
from app.models import StoredFile, User
from app.schemas.files import FileCompleteIn, FileInitIn

READ = [Depends(require_permission("file:read"))]
WRITE = [Depends(require_permission("file:write"))]

router = APIRouter(prefix="/files", tags=["files"])

# 上传白名单：扩展名 → 文件头魔数（None 表示纯文本，没有固定魔数）
# 只信扩展名会被改后缀绕过，只信客户端 content_type 更不可靠，这里两者合起来校验
ALLOWED_SUFFIX = {
    ".pdf": b"%PDF",
    ".png": b"\x89PNG\r\n\x1a\n",
    ".jpg": b"\xff\xd8\xff",
    ".jpeg": b"\xff\xd8\xff",
    ".webp": b"RIFF",
    ".docx": b"PK\x03\x04",
    ".xlsx": b"PK\x03\x04",
    ".zip": b"PK\x03\x04",
    ".txt": None,
    ".md": None,
    ".csv": None,
}


def _check_filename(filename: str) -> str:
    """校验扩展名是否在白名单内，不合法直接 422；返回小写扩展名。"""
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_SUFFIX:
        allowed = "、".join(sorted(item.lstrip(".") for item in ALLOWED_SUFFIX))
        raise ValidationError(f"不支持的文件类型，仅允许：{allowed}")
    return suffix


def _check_magic(path: Path, suffix: str) -> None:
    """合并前读文件头比对魔数，防止把可执行文件改成 .png 上传。"""
    expected = ALLOWED_SUFFIX.get(suffix)
    if not expected:
        return
    with path.open("rb") as fh:
        head = fh.read(len(expected))
    if head[: len(expected)] != expected:
        raise ValidationError("文件内容与扩展名不匹配，已拒绝")


def _chunks(raw: str | None) -> set[int]:
    try:
        values = json.loads(raw or "[]")
        return {int(v) for v in values}
    except (TypeError, ValueError):
        return set()


def _file_dict(row: StoredFile, uploaded: set[int] | None = None) -> dict:
    uploaded = uploaded if uploaded is not None else _chunks(row.uploaded_chunks)
    total = row.total_chunks or 0
    return {
        "file_id": row.file_id,
        "filename": row.filename,
        "content_type": row.content_type,
        "total_size": row.total_size,
        "chunk_size": row.chunk_size,
        "total_chunks": total,
        "uploaded_chunks": sorted(uploaded),
        "missing_chunks": [i for i in range(total) if i not in uploaded],
        "status": row.status,
        "sha256": row.sha256,
        "download_path": (
            f"{settings.api_prefix}/files/{row.file_id}/download"
            if row.status == 2 else None
        ),
    }


def _get_owned_file(db: Session, file_id: str, user: User, lock: bool = False) -> StoredFile:
    stmt = select(StoredFile).where(StoredFile.file_id == file_id, StoredFile.deleted == 0)
    if lock:
        stmt = stmt.with_for_update()
    row = db.scalar(stmt)
    if not row:
        raise NotFoundError("文件不存在")
    ensure_owner(user, row.user_id)
    return row


def _part_path(file_id: str) -> Path:
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    return settings.upload_dir / f"{file_id}.part"


def _final_path(file_id: str) -> Path:
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    return settings.upload_dir / file_id


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _iter_range(path: Path, start: int, length: int, block_size: int = 256 * 1024):
    with path.open("rb") as fh:
        fh.seek(start)
        remaining = length
        while remaining > 0:
            data = fh.read(min(block_size, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data


# 讲稿：第4页 第1点（初始化：有相同指纹就秒传，有未完成记录就续传）
@router.post("", dependencies=WRITE)
def init_upload(
    payload: FileInitIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """初始化上传：命中已完成的 sha256 直接秒传，命中未完成记录则返回断点。"""
    if payload.total_size > settings.upload_max_bytes:
        raise ValidationError(f"文件不能超过 {settings.upload_max_bytes // (1024 * 1024)}MB")
    filename = Path(payload.filename).name.strip() or "file"
    _check_filename(filename)
    if payload.sha256:
        done = db.scalar(
            select(StoredFile)
            .where(
                StoredFile.user_id == current.id,
                StoredFile.sha256 == payload.sha256,
                StoredFile.status == 2,
                StoredFile.deleted == 0,
            )
            .order_by(StoredFile.id.desc())
        )
        if done:
            return {**_file_dict(done), "completed": True, "instant": True}
        pending = db.scalar(
            select(StoredFile)
            .where(
                StoredFile.user_id == current.id,
                StoredFile.sha256 == payload.sha256,
                StoredFile.total_size == payload.total_size,
                StoredFile.status == 1,
                StoredFile.deleted == 0,
            )
            .order_by(StoredFile.id.desc())
        )
        if pending:
            return {**_file_dict(pending), "completed": False, "instant": False}

    chunk_size = payload.chunk_size or settings.upload_default_chunk_size
    chunk_size = min(chunk_size, settings.upload_max_chunk_size, payload.total_size)
    total_chunks = (payload.total_size + chunk_size - 1) // chunk_size
    row = StoredFile(
        file_id=os.urandom(16).hex(),
        user_id=current.id,
        filename=filename,
        content_type=payload.content_type,
        total_size=payload.total_size,
        chunk_size=chunk_size,
        total_chunks=total_chunks,
        uploaded_chunks="[]",
        status=1,
        sha256=payload.sha256,
    )
    db.add(row)
    db.commit()
    # 预分配稀疏文件，后续分片按偏移写入，天然支持乱序
    part = _part_path(row.file_id)
    with part.open("wb") as fh:
        fh.truncate(payload.total_size)
    return {**_file_dict(row, set()), "completed": False, "instant": False}


# 讲稿：第4页 第2点（传分片：按 index×chunk_size 偏移写入，重复上传即覆盖）
@router.put("/{file_id}/chunks/{index}", dependencies=WRITE)
async def upload_chunk(
    file_id: str,
    index: int,
    request: Request,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """上传单个分片：按 index*chunk_size 偏移写入，重复上传同一片会覆盖。"""
    row = _get_owned_file(db, file_id, current, lock=True)
    if row.status == 2:
        raise ValidationError("文件已上传完成")
    if index < 0 or index >= row.total_chunks:
        raise ValidationError("分片下标越界")
    body = await request.body()
    expected = min(row.chunk_size, row.total_size - index * row.chunk_size)
    if len(body) != expected:
        raise ValidationError(f"分片大小不正确，期望 {expected} 字节")
    part = _part_path(file_id)
    if not part.exists():
        with part.open("wb") as fh:
            fh.truncate(row.total_size)
    with part.open("r+b") as fh:
        fh.seek(index * row.chunk_size)
        fh.write(body)
    uploaded = _chunks(row.uploaded_chunks)
    uploaded.add(index)
    row.uploaded_chunks = json.dumps(sorted(uploaded))
    db.commit()
    return {
        "file_id": file_id,
        "index": index,
        "received": len(body),
        "uploaded_chunks": sorted(uploaded),
        "total_chunks": row.total_chunks,
    }


# 讲稿：第4页 第3点（查询已传 / 缺失的分片）
@router.get("/{file_id}", dependencies=READ)
def file_meta(
    file_id: str,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """查询上传进度与缺失分片，用于断点续传。"""
    return _file_dict(_get_owned_file(db, file_id, current))


# 讲稿：第4页 第4点（合并：缺片检查、整文件 sha256、原子改名）
@router.post("/{file_id}/complete", dependencies=WRITE)
def complete_upload(
    file_id: str,
    payload: FileCompleteIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """合并完成：校验分片齐全与 sha256 后把 .part 原子重命名为正式文件。"""
    row = _get_owned_file(db, file_id, current, lock=True)
    if row.status == 2:
        return _file_dict(row)
    missing = [i for i in range(row.total_chunks) if i not in _chunks(row.uploaded_chunks)]
    if missing:
        raise ValidationError(f"仍有 {len(missing)} 个分片未上传")
    part = _part_path(file_id)
    if not part.exists() or part.stat().st_size != row.total_size:
        raise ValidationError("分片文件不完整，请重新上传")
    actual = _sha256(part)
    expected = payload.sha256 or row.sha256
    if expected and actual.lower() != expected.lower():
        raise ValidationError("文件校验失败，sha256 不一致")
    # 哈希只能证明分片没被改坏，证明不了文件类型；这里再按文件头校验一次
    _check_magic(part, Path(row.filename).suffix.lower())
    final = _final_path(file_id)
    os.replace(part, final)
    row.sha256 = actual
    row.storage_path = str(final)
    row.status = 2
    db.commit()
    return _file_dict(row)


# 讲稿：第4页 下载（HTTP Range，返回 206 和 Content-Range，不合法返回 416）
@router.get("/{file_id}/download", dependencies=READ)
def download(
    file_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
):
    """下载文件：支持单段 Range，返回 206 与 Content-Range，便于断点续传。"""
    row = _get_owned_file(db, file_id, current)
    if row.status != 2 or not row.storage_path:
        raise ValidationError("文件尚未上传完成")
    path = Path(row.storage_path)
    if not path.exists():
        raise NotFoundError("文件已过期或被清理")
    size = path.stat().st_size
    start, end = 0, size - 1
    status = 200
    range_header = request.headers.get("range", "")
    if range_header.startswith("bytes="):
        spec = range_header[6:].split(",", 1)[0].strip()
        left, _, right = spec.partition("-")
        try:
            if left:
                start = int(left)
                end = int(right) if right else size - 1
            elif right:
                length = int(right)
                start = max(size - length, 0)
        except ValueError:
            start, end = 0, -1
        if start < 0 or end < start or start >= size:
            return Response(
                status_code=416,
                headers={"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes"},
            )
        end = min(end, size - 1)
        status = 206
    length = end - start + 1
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(length),
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(row.filename)}",
    }
    if status == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(
        _iter_range(path, start, length),
        status_code=status,
        media_type=row.content_type or "application/octet-stream",
        headers=headers,
    )
