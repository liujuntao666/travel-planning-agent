"""后台操作审计：把写操作的变更前后快照落到 t_operation_log。

约定：
1. 只记录后台（管理端）写操作，读接口不记；
2. record 只 add 不 commit，跟随业务事务一起提交，避免业务回滚后留下假日志；
3. before/after 存字段快照，既用于追责，也能据此手工还原被改动的记录。
"""
import json
from typing import Any, Iterable

from fastapi import Request
from sqlalchemy.orm import Session

from app.common.logging import get_logger
from app.models import OperationLog, User

log = get_logger(__name__)

# 单段快照上限，防止大字段把日志表撑爆
MAX_SNAPSHOT = 4000


def snapshot(obj: Any, fields: Iterable[str]) -> dict:
    """按字段名取对象快照；时间转 ISO 字符串，其余交给 json 的 default 处理。"""
    data: dict[str, Any] = {}
    for field in fields:
        value = getattr(obj, field, None)
        if hasattr(value, "isoformat"):
            value = value.isoformat()
        data[field] = value
    return data


def _dump(payload: dict | None) -> str | None:
    """快照序列化为 JSON 文本；超长时截断并标注，避免日志行过长。"""
    if payload is None:
        return None
    text = json.dumps(payload, ensure_ascii=False, default=str)
    return text if len(text) <= MAX_SNAPSHOT else text[:MAX_SNAPSHOT] + "…(截断)"


def _client_ip(request: Request | None) -> str | None:
    """取真实来源 IP：优先代理透传的 X-Forwarded-For，其次连接地址。"""
    if request is None:
        return None
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


def _trace_id(request: Request | None) -> str | None:
    """取请求追踪号，便于与访问日志对齐排查。"""
    if request is None:
        return None
    return getattr(request.state, "trace_id", None) or request.headers.get("x-trace-id")


def record(
    db: Session,
    operator: User | None,
    module: str,
    action: str,
    target_type: str | None = None,
    target_id: Any = None,
    summary: str | None = None,
    before: dict | None = None,
    after: dict | None = None,
    request: Request | None = None,
    result: str = "SUCCESS",
) -> None:
    """落一条审计日志；调用方负责 commit（与业务写入共用一个事务）。"""
    row = OperationLog(
        operator_id=getattr(operator, "id", None),
        operator_name=getattr(operator, "username", None) or getattr(operator, "nickname", None),
        module=module,
        action=action,
        target_type=target_type,
        target_id=None if target_id is None else str(target_id),
        summary=(summary or "")[:255] or None,
        before_json=_dump(before),
        after_json=_dump(after),
        ip=_client_ip(request),
        trace_id=_trace_id(request),
        result=result,
    )
    db.add(row)
