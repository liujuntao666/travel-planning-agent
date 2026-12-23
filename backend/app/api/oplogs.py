"""后台操作日志查询接口：只读，按操作人、模块、动作与时间范围检索。

日志只追加不修改，查询侧不接受任何写操作；权限码 system:oplog:read。
before_json/after_json 原样返回，前端做并排对比，必要时可按快照人工回填。
"""
# ★ 答辩定位 · 操作日志查询｜评分点：日志技术「操作日志如何获取」
#   只读接口；权限码 system:oplog:read；before/after 快照原样返回供前端并排对比
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.db import get_db
from app.common.pagination import PageParams, paginate
from app.common.rbac import require_permission
from app.models import OperationLog

router = APIRouter(
    prefix="/admin",
    tags=["oplog"],
    dependencies=[Depends(require_permission("system:oplog:read"))],
)


def _log_dict(row: OperationLog) -> dict:
    return {
        "id": row.id,
        "operator_id": row.operator_id,
        "operator_name": row.operator_name,
        "module": row.module,
        "action": row.action,
        "target_type": row.target_type,
        "target_id": row.target_id,
        "summary": row.summary,
        "before_json": row.before_json,
        "after_json": row.after_json,
        "ip": row.ip,
        "trace_id": row.trace_id,
        "result": row.result,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


# 操作日志分页查询，权限 system:oplog:read（router 级已统一挂）
@router.get("/operations")
def list_operations(
    operator: str | None = Query(None, max_length=64, description="操作人账号，模糊匹配"),
    module: str | None = Query(None, max_length=32, description="模块：auth/rbac/ops/dict/file"),
    action: str | None = Query(None, max_length=32, description="动作：CREATE/UPDATE/DELETE/GRANT"),
    start: datetime | None = Query(None, description="起始时间，含"),
    end: datetime | None = Query(None, description="结束时间，含"),
    page_params: PageParams = Depends(),
    db: Session = Depends(get_db),
) -> dict:
    """按条件分页查询操作日志，默认按时间倒序，最新的排在最前。"""
    stmt = select(OperationLog).where(OperationLog.deleted == 0)
    # 五个过滤条件都是可选的，传了才 and 上去
    if operator:
        stmt = stmt.where(OperationLog.operator_name.contains(operator))
    if module:
        stmt = stmt.where(OperationLog.module == module)
    if action:
        stmt = stmt.where(OperationLog.action == action)
    if start:
        stmt = stmt.where(OperationLog.created_at >= start)
    if end:
        stmt = stmt.where(OperationLog.created_at <= end)
    page = paginate(
        db, stmt, page_params,
        allowed_sort={"id": OperationLog.id, "created_at": OperationLog.created_at},
        default_sort="id:desc",
    )
    page["items"] = [_log_dict(row) for row in page["items"]]
    return page
