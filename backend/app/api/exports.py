"""导出文件下载：用短时签名令牌换取文件，不再依赖 /static 公开目录直读。

令牌由列表/创建接口签发（id + 过期时间 + HMAC 签名），无状态、不落库；
这样浏览器可以直接 window.open，不必在请求头里带 Authorization。
"""
from pathlib import Path

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.common.config import settings
from app.common.db import get_db
from app.common.errors import NotFoundError
from app.export.service import FORMAT_MIME, verify_download_token
from app.models import TripExport

router = APIRouter(prefix="/exports", tags=["exports"])


@router.get("/download")
def download_export(token: str = Query(..., min_length=8, max_length=128),
                    db: Session = Depends(get_db)) -> FileResponse:
    """校验签名令牌后返回文件流；令牌过期、被篡改或文件已清理统一返回 404。"""
    export_id = verify_download_token(token)
    row = db.get(TripExport, export_id)
    if not row or row.deleted or row.expired_flag or row.status != 2:
        raise NotFoundError("文件不存在或已过期")
    # file_url 里可能带 CDN 前缀，这里只取文件名，防止路径穿越
    path = settings.export_dir / Path(row.file_url or "").name
    if not path.exists():
        raise NotFoundError("文件不存在或已过期")
    return FileResponse(
        path,
        media_type=FORMAT_MIME.get(row.format, "application/octet-stream"),
        filename=path.name,
    )
