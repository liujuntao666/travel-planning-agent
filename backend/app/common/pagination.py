"""列表查询三件套：分页参数、排序解析、统一返回结构。

排序字段必须走白名单映射到真实列对象，既防止把用户输入直接拼进 SQL，
也避免传入不存在的属性导致 ORM 报错；过滤条件由各接口自行追加。
"""
# ══════════════════════════════════════════════════════════════════
# 列表分页与排序白名单（公共工具）
# (4) 工具类提取：所有列表接口共用 PageParams / paginate；
# (7) RESTful 列表统一返回 {items, total, page, page_size}；
#     排序字段走白名单，既防 SQL 注入，也防止字段拼错。
# ══════════════════════════════════════════════════════════════════
from typing import Any

from fastapi import Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.common.config import settings
from app.common.errors import ValidationError


class PageParams:
    """列表三件套：分页、过滤（由各接口显式声明）、排序。"""

    def __init__(
        self,
        page: int = Query(1, ge=1, description="页码，从 1 开始"),
        page_size: int = Query(
            settings.default_page_size,
            ge=1,
            le=settings.max_page_size,
            description="每页条数，上限 100",
        ),
        sort: str | None = Query(None, description="排序字段:asc|desc，字段需在白名单内"),
    ) -> None:
        self.page = page
        self.page_size = page_size
        self.sort = sort


def _resolve_sort(sort: str | None, allowed: dict[str, Any], default: str):
    """把 "字段:方向" 解析为 (列对象, 是否倒序)；字段不在白名单或方向非法即 422。"""
    # 白名单里是真实 ORM 列对象，避免把用户输入直接拼进 SQL
    raw = (sort or default).strip()
    field, _, direction = raw.partition(":")
    direction = (direction or "desc").lower()
    # 白名单同时承担防注入与防拼错：只接受映射表里登记过的字段名
    if field not in allowed:
        raise ValidationError(
            f"不支持的排序字段「{field}」，可选：{', '.join(sorted(allowed))}"
        )
    if direction not in {"asc", "desc"}:
        raise ValidationError("排序方向仅支持 asc 或 desc")
    return allowed[field], direction == "desc"


def paginate(
    db: Session,
    stmt,
    params: PageParams,
    allowed_sort: dict[str, Any],
    default_sort: str,
) -> dict:
    """对任意 select 语句做总数统计 + 排序 + 分页，返回统一结构。

    总数用子查询重新 count，调用方传入的过滤条件会自动生效；
    排序必须在分页之前应用，否则会先截断再排序得到错误结果。
    """
    # 先 count 总数，再排序，最后 offset/limit，保证分页结果正确
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    column, desc = _resolve_sort(params.sort, allowed_sort, default_sort)
    rows = db.scalars(
        stmt.order_by(column.desc() if desc else column.asc())
        .offset((params.page - 1) * params.page_size)
        .limit(params.page_size)
    ).all()
    return {
        "items": rows,
        "total": total,
        "page": params.page,
        "page_size": params.page_size,
    }
