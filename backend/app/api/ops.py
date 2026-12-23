"""运营配置接口：线路库模板与智能体话术风格的增删改查。

读接口要求 ops:*:read，写接口要求 ops:*:write；所有列表走统一分页与排序白名单。
运营配置读多写少，这里不做缓存，避免后台修改后需要额外失效逻辑。
"""
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.common.auth import get_current_user
from app.common.db import get_db
from app.common.errors import ConflictError, NotFoundError
from app.common.oplog import record, snapshot
from app.common.pagination import PageParams, paginate
from app.common.rbac import require_permission
from app.models import AgentPersona, RouteTemplate, User
from app.schemas.ops import (
    AgentPersonaCreateIn,
    AgentPersonaUpdateIn,
    RouteTemplateCreateIn,
    RouteTemplateUpdateIn,
)

ROUTE_READ = [Depends(require_permission("ops:route:read"))]
ROUTE_WRITE = [Depends(require_permission("ops:route:write"))]
PERSONA_READ = [Depends(require_permission("ops:persona:read"))]
PERSONA_WRITE = [Depends(require_permission("ops:persona:write"))]

# 审计快照关注的字段，避免把整行（含时间戳）都塞进日志
ROUTE_FIELDS = ("route_code", "route_name", "city", "days", "tags", "status")
PERSONA_FIELDS = ("persona_code", "persona_name", "style", "prompt", "status")

router = APIRouter(prefix="/ops", tags=["ops"])


def _route_dict(row: RouteTemplate) -> dict:
    return {
        "id": row.id,
        "route_code": row.route_code,
        "title": row.title,
        "city": row.city,
        "day_count": row.day_count,
        "tags": row.tags,
        "summary": row.summary,
        "content": row.content,
        "status": row.status,
        "sort_no": row.sort_no,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _persona_dict(row: AgentPersona) -> dict:
    return {
        "id": row.id,
        "persona_code": row.persona_code,
        "persona_name": row.persona_name,
        "tone": row.tone,
        "greeting": row.greeting,
        "system_prompt": row.system_prompt,
        "status": row.status,
        "sort_no": row.sort_no,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


# ------------------------------------------------------------------ 线路库
@router.get("/routes", dependencies=ROUTE_READ)
def list_routes(
    keyword: str | None = Query(None, max_length=64),
    city: str | None = Query(None, max_length=64),
    status: int | None = Query(None, ge=0, le=1),
    page_params: PageParams = Depends(),
    db: Session = Depends(get_db),
) -> dict:
    """线路库列表：支持标题/编码/标签搜索，按城市与状态过滤。"""
    stmt = select(RouteTemplate).where(RouteTemplate.deleted == 0)
    if keyword:
        stmt = stmt.where(or_(
            RouteTemplate.title.contains(keyword),
            RouteTemplate.route_code.contains(keyword),
            RouteTemplate.tags.contains(keyword),
        ))
    if city:
        stmt = stmt.where(RouteTemplate.city == city)
    if status is not None:
        stmt = stmt.where(RouteTemplate.status == status)
    page = paginate(
        db, stmt, page_params,
        allowed_sort={"id": RouteTemplate.id, "route_code": RouteTemplate.route_code,
                      "day_count": RouteTemplate.day_count, "sort_no": RouteTemplate.sort_no},
        default_sort="sort_no:asc",
    )
    page["items"] = [_route_dict(row) for row in page["items"]]
    return page


@router.post("/routes", dependencies=ROUTE_WRITE)
def create_route(
    payload: RouteTemplateCreateIn,
    request: Request,
    db: Session = Depends(get_db),
    operator: User = Depends(get_current_user),
) -> dict:
    """新建线路模板：route_code 不允许重复，软删过的编码同样占用。"""
    exists = db.scalar(select(RouteTemplate).where(RouteTemplate.route_code == payload.route_code))
    if exists:
        raise ConflictError("线路编码已存在")
    row = RouteTemplate(**payload.model_dump())
    db.add(row)
    db.flush()
    record(db, operator, "ops", "CREATE", "t_route_template", row.id,
           f"新增线路 {row.route_code}", None, snapshot(row, ROUTE_FIELDS), request)
    db.commit()
    return _route_dict(row)


@router.patch("/routes/{route_id}", dependencies=ROUTE_WRITE)
def update_route(
    route_id: int,
    payload: RouteTemplateUpdateIn,
    request: Request,
    db: Session = Depends(get_db),
    operator: User = Depends(get_current_user),
) -> dict:
    """修改线路模板；编码不可改，其余字段按传入值覆盖。"""
    row = db.scalar(select(RouteTemplate).where(
        RouteTemplate.id == route_id, RouteTemplate.deleted == 0
    ))
    if not row:
        raise NotFoundError("线路不存在")
    before = snapshot(row, ROUTE_FIELDS)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(row, field, value)
    db.flush()
    record(db, operator, "ops", "UPDATE", "t_route_template", row.id,
           f"修改线路 {row.route_code}", before, snapshot(row, ROUTE_FIELDS), request)
    db.commit()
    return _route_dict(row)


@router.delete("/routes/{route_id}", dependencies=ROUTE_WRITE)
def delete_route(
    route_id: int,
    request: Request,
    db: Session = Depends(get_db),
    operator: User = Depends(get_current_user),
) -> dict:
    """软删线路模板；历史记录保留，列表不再返回。"""
    row = db.scalar(select(RouteTemplate).where(
        RouteTemplate.id == route_id, RouteTemplate.deleted == 0
    ))
    if not row:
        raise NotFoundError("线路不存在")
    before = snapshot(row, ROUTE_FIELDS)
    row.deleted = 1
    record(db, operator, "ops", "DELETE", "t_route_template", row.id,
           f"删除线路 {row.route_code}", before, None, request)
    db.commit()
    return {"id": route_id, "deleted": True}


# ------------------------------------------------------------------ 话术风格
@router.get("/personas", dependencies=PERSONA_READ)
def list_personas(
    keyword: str | None = Query(None, max_length=64),
    status: int | None = Query(None, ge=0, le=1),
    page_params: PageParams = Depends(),
    db: Session = Depends(get_db),
) -> dict:
    """话术风格列表：支持名称/编码搜索与状态过滤。"""
    stmt = select(AgentPersona).where(AgentPersona.deleted == 0)
    if keyword:
        stmt = stmt.where(or_(
            AgentPersona.persona_name.contains(keyword),
            AgentPersona.persona_code.contains(keyword),
            AgentPersona.tone.contains(keyword),
        ))
    if status is not None:
        stmt = stmt.where(AgentPersona.status == status)
    page = paginate(
        db, stmt, page_params,
        allowed_sort={"id": AgentPersona.id, "persona_code": AgentPersona.persona_code,
                      "sort_no": AgentPersona.sort_no},
        default_sort="sort_no:asc",
    )
    page["items"] = [_persona_dict(row) for row in page["items"]]
    return page


@router.post("/personas", dependencies=PERSONA_WRITE)
def create_persona(payload: AgentPersonaCreateIn, db: Session = Depends(get_db)) -> dict:
    """新增话术风格：persona_code 唯一。"""
    exists = db.scalar(select(AgentPersona).where(
        AgentPersona.persona_code == payload.persona_code
    ))
    if exists:
        raise ConflictError("话术风格编码已存在")
    row = AgentPersona(**payload.model_dump())
    db.add(row)
    db.commit()
    return _persona_dict(row)


@router.patch("/personas/{persona_id}", dependencies=PERSONA_WRITE)
def update_persona(
    persona_id: int, payload: AgentPersonaUpdateIn, db: Session = Depends(get_db)
) -> dict:
    """修改话术风格；编码不可改。"""
    row = db.scalar(select(AgentPersona).where(
        AgentPersona.id == persona_id, AgentPersona.deleted == 0
    ))
    if not row:
        raise NotFoundError("话术风格不存在")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(row, field, value)
    db.commit()
    return _persona_dict(row)


@router.delete("/personas/{persona_id}", dependencies=PERSONA_WRITE)
def delete_persona(persona_id: int, db: Session = Depends(get_db)) -> dict:
    """软删话术风格。"""
    row = db.scalar(select(AgentPersona).where(
        AgentPersona.id == persona_id, AgentPersona.deleted == 0
    ))
    if not row:
        raise NotFoundError("话术风格不存在")
    row.deleted = 1
    db.commit()
    return {"id": persona_id, "deleted": True}
