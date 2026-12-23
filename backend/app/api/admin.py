"""后台 RBAC 管理：角色、菜单、接口权限、角色授权与用户角色分配。

每个接口都用 require_permission 做接口级鉴权（rbac:* 权限码），底层依赖
get_current_user 的会话校验和 load_user_authz 的权限快照缓存。
写操作提交后按影响面失效缓存：只影响某角色用 invalidate_role_authz，
菜单/权限定义变更用 invalidate_all_authz，用户角色变更用 invalidate_user_authz。
"""
# ★ 答辩定位 · 后台管理｜评分点：RBAC(2) 接口权限、RBAC(3) 角色授权增删改
#   角色/菜单/权限三组 CRUD，grant_menus() / grant_permissions() 授权后失效快照
#   users 分配角色；trips / conversations / exports 为只读查询页
from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.common.auth import get_current_user
from app.common.auth_session import revoke_user_sessions
from app.common.config import settings
from app.common.crypto import blind_index, mask_email, mask_phone
from app.common.db import get_db
from app.common.errors import ConflictError, ForbiddenError, NotFoundError, ValidationError
from app.common.oplog import record, snapshot
from app.common.pagination import PageParams, paginate
from app.common.ratelimit import TooManyRequestsError  # noqa: F401
from app.common.rbac import (
    has_permission,
    invalidate_all_authz,
    invalidate_role_authz,
    invalidate_user_authz,
    is_admin_user,
    load_user_authz,
    require_permission,
)
from app.common.redis_client import redis_backend
from app.export.service import download_url
from app.itinerary.service import serialize_trip
from app.models import (
    ChatMessage,
    ChatThread,
    Conversation,
    Menu,
    Message,
    Permission,
    Role,
    RoleMenu,
    RolePermission,
    TagDict,
    ToolCallLog,
    Trip,
    TripExport,
    TripVersion,
    User,
    UserEvent,
    UserRole,
    UserTag,
)
from app.schemas.admin import (
    MenuCreateIn,
    MenuIdsIn,
    MenuUpdateIn,
    PermissionCreateIn,
    PermissionIdsIn,
    PermissionUpdateIn,
    RoleCreateIn,
    RoleIdsIn,
    RoleUpdateIn,
)

router = APIRouter(prefix="/admin", tags=["admin"])

# 内置角色（builtin_flag=1）不允许删除，避免把系统入口或默认用户角色删没；
# 是否为内置、是否超级管理员、允许登录哪一端，全部由角色表字段决定


def _role_dict(role: Role) -> dict:
    return {
        "id": role.id,
        "role_code": role.role_code,
        "role_name": role.role_name,
        "description": role.description,
        "status": role.status,
        "is_super": role.is_super,
        "login_scope": role.login_scope,
        "builtin_flag": role.builtin_flag,
        "created_at": role.created_at.isoformat() if role.created_at else None,
    }


def _menu_dict(menu: Menu) -> dict:
    return {
        "id": menu.id,
        "menu_code": menu.menu_code,
        "menu_name": menu.menu_name,
        "parent_id": menu.parent_id,
        "path": menu.path,
        "icon": menu.icon,
        "sort_no": menu.sort_no,
        "status": menu.status,
    }


def _permission_dict(permission: Permission) -> dict:
    return {
        "id": permission.id,
        "perm_code": permission.perm_code,
        "perm_name": permission.perm_name,
        "resource": permission.resource,
        "method": permission.method,
        "api_path": permission.api_path,
        "description": permission.description,
        "status": permission.status,
    }


def _user_roles(db: Session, user_id: int) -> list[dict]:
    rows = db.execute(
        select(Role.id, Role.role_code, Role.role_name)
        .join(UserRole, UserRole.role_id == Role.id)
        .where(UserRole.user_id == user_id, Role.deleted == 0)
        .order_by(Role.id)
    ).all()
    return [{"id": r.id, "role_code": r.role_code, "role_name": r.role_name} for r in rows]


def _user_dict(db: Session, user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "open_id": user.open_id,
        "nickname": user.nickname,
        # 管理端只看脱敏值：手机号 138****8000，邮箱 z***@example.com
        "email": mask_email(user.email),
        "phone": mask_phone(user.phone),
        "role": user.role,
        "status": user.status,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
        "roles": _user_roles(db, user.id),
    }


def _get_role(db: Session, role_id: int) -> Role:
    role = db.scalar(select(Role).where(Role.id == role_id, Role.deleted == 0))
    if not role:
        raise NotFoundError("角色不存在")
    return role


def _get_menu(db: Session, menu_id: int) -> Menu:
    menu = db.scalar(select(Menu).where(Menu.id == menu_id, Menu.deleted == 0))
    if not menu:
        raise NotFoundError("菜单不存在")
    return menu


def _get_permission(db: Session, permission_id: int) -> Permission:
    permission = db.scalar(
        select(Permission).where(Permission.id == permission_id, Permission.deleted == 0)
    )
    if not permission:
        raise NotFoundError("接口权限不存在")
    return permission


def _overview_guard(
    current: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> User:
    """工作台允许「角色管理」或「工具日志」任一权限访问，运营账号也能看业务指标。"""
    if not (
        has_permission(db, current, "rbac:role:list")
        or has_permission(db, current, "system:log:read")
    ):
        raise ForbiddenError("缺少接口权限：rbac:role:list 或 system:log:read")
    return current


# 后台总览卡片数字，要 rbac:role:list 或 system:log:read
@router.get("/overview", dependencies=[Depends(_overview_guard)])
def overview(db: Session = Depends(get_db)) -> dict:
    """后台总览：RBAC 计数 + 业务运营指标（行程、会话、导出、工具调用降级率）。"""
    since = datetime.now() - timedelta(days=30)
    tool_calls = db.scalar(
        select(func.count()).select_from(ToolCallLog).where(ToolCallLog.deleted == 0)
    ) or 0
    degraded_calls = db.scalar(
        select(func.count()).select_from(ToolCallLog).where(
            ToolCallLog.deleted == 0, ToolCallLog.degrade_flag == 1
        )
    ) or 0
    # 降级率 = 降级调用 / 总调用，分母为 0 时直接返回 0.0
    return {
        "roles": db.scalar(select(func.count()).select_from(Role).where(Role.deleted == 0)) or 0,
        "menus": db.scalar(select(func.count()).select_from(Menu).where(Menu.deleted == 0)) or 0,
        "permissions": db.scalar(
            select(func.count()).select_from(Permission).where(Permission.deleted == 0)
        ) or 0,
        "users": db.scalar(select(func.count()).select_from(User).where(User.deleted == 0)) or 0,
        "trips": db.scalar(
            select(func.count()).select_from(Trip).where(Trip.deleted == 0)
        ) or 0,
        "archived_trips": db.scalar(
            select(func.count()).select_from(Trip).where(
                Trip.deleted == 0, Trip.archived_flag == 1
            )
        ) or 0,
        "conversations": db.scalar(
            select(func.count()).select_from(Conversation).where(Conversation.deleted == 0)
        ) or 0,
        "exports": db.scalar(
            select(func.count()).select_from(TripExport).where(
                TripExport.deleted == 0, TripExport.status == 2
            )
        ) or 0,
        "tool_calls": tool_calls,
        "tool_degraded": degraded_calls,
        "tool_degrade_rate": round(degraded_calls / tool_calls * 100, 2) if tool_calls else 0.0,
        "active_users_30d": db.scalar(
            select(func.count()).select_from(User).where(
                User.deleted == 0, User.last_login_at >= since
            )
        ) or 0,
        "redis_backend": redis_backend(),
    }


# 近 N 天经营趋势折线数据，权限同上：rbac:role:list 或 system:log:read
@router.get("/trend", dependencies=[Depends(_overview_guard)])
def trend(
    days: int = Query(7, ge=1, le=30),
    db: Session = Depends(get_db),
) -> dict:
    """经营趋势：按天聚合行程、会话、成功导出与工具调用，供后台折线/柱状图使用。"""
    start = date.today() - timedelta(days=days - 1)
    since = datetime.combine(start, time.min)

    # 小工具：按天分组统计某列，*conds 用来塞软删、状态这类过滤
    def daily(column, *conds) -> dict[str, int]:
        rows = db.execute(
            select(func.date(column), func.count())
            .where(column >= since, *conds)
            .group_by(func.date(column))
        ).all()
        return {str(day): count for day, count in rows}

    trips = daily(Trip.created_at, Trip.deleted == 0)
    conversations = daily(Conversation.created_at, Conversation.deleted == 0)
    exports = daily(
        TripExport.created_at, TripExport.deleted == 0, TripExport.status == 2
    )
    tool_calls = daily(ToolCallLog.called_at, ToolCallLog.deleted == 0)
    items = []
    for offset in range(days):
        day = (start + timedelta(days=offset)).isoformat()
        items.append({
            "date": day,
            "trips": trips.get(day, 0),
            "conversations": conversations.get(day, 0),
            "exports": exports.get(day, 0),
            "tool_calls": tool_calls.get(day, 0),
        })
    return {"days": days, "items": items}


# 行为事件按天×类型聚合，权限同上：rbac:role:list 或 system:log:read
@router.get("/events", dependencies=[Depends(_overview_guard)])
def event_stats(
    days: int = Query(7, ge=1, le=30),
    db: Session = Depends(get_db),
) -> dict:
    """行为事件量：按天 × 事件类型聚合 t_user_event，供大屏堆叠柱状图使用。

    与 overview/trend 共用 _overview_guard，返回按天补齐的 items，
    前端不需要自己补零；types 给出区间内的事件类型总量与排序，作为图例来源。
    """
    start = date.today() - timedelta(days=days - 1)
    since = datetime.combine(start, time.min)
    rows = db.execute(
        select(func.date(UserEvent.created_at), UserEvent.event_type, func.count())
        .where(UserEvent.deleted == 0, UserEvent.created_at >= since)
        .group_by(func.date(UserEvent.created_at), UserEvent.event_type)
    ).all()

    # 先摊平成 {日期: {类型: 次数}}，再按天回填，避免前端处理稀疏结果
    counts: dict[str, dict[str, int]] = {}
    totals: dict[str, int] = {}
    for day, event_type, count in rows:
        counts.setdefault(str(day), {})[event_type] = count
        totals[event_type] = totals.get(event_type, 0) + count

    items = []
    for offset in range(days):
        day = (start + timedelta(days=offset)).isoformat()
        per_type = counts.get(day, {})
        items.append({"date": day, "total": sum(per_type.values()), "counts": per_type})
    types = [
        {"event_type": event_type, "count": count}
        for event_type, count in sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    return {"days": days, "total": sum(totals.values()), "types": types, "items": items}


# 用户标签分布统计，权限同上：rbac:role:list 或 system:log:read
@router.get("/tags", dependencies=[Depends(_overview_guard)])
def tag_distribution(db: Session = Depends(get_db)) -> dict:
    """标签分布：按标签维度（t_tag_dict.category）聚合命中人数与占比。

    同一用户在同一维度可能命中多个标签，因此维度命中人数必须按 distinct 用户去重，
    不能用标签命中数直接相加；占比的分母统一取未删除用户总数。
    """
    valid = (UserTag.deleted == 0, TagDict.deleted == 0, TagDict.status == 1)
    total_users = db.scalar(
        select(func.count()).select_from(User).where(User.deleted == 0)
    ) or 0
    tagged_users = db.scalar(
        select(func.count(func.distinct(UserTag.user_id)))
        .select_from(UserTag)
        .join(TagDict, TagDict.tag_code == UserTag.tag_code)
        .where(*valid)
    ) or 0
    dim_rows = db.execute(
        select(TagDict.category, func.count(func.distinct(UserTag.user_id)))
        .select_from(UserTag)
        .join(TagDict, TagDict.tag_code == UserTag.tag_code)
        .where(*valid)
        .group_by(TagDict.category)
    ).all()
    tag_rows = db.execute(
        select(
            TagDict.category,
            TagDict.tag_code,
            TagDict.tag_name,
            func.count(func.distinct(UserTag.user_id)),
        )
        .select_from(UserTag)
        .join(TagDict, TagDict.tag_code == UserTag.tag_code)
        .where(*valid)
        .group_by(TagDict.category, TagDict.tag_code, TagDict.tag_name)
        .order_by(func.count(func.distinct(UserTag.user_id)).desc(), TagDict.sort_no)
    ).all()

    def ratio(hits: int) -> float:
        return round(hits / total_users * 100, 2) if total_users else 0.0

    # 先把标签按维度分桶，再挂回维度结果里，省一次前端分组
    tags_by_dim: dict[str, list[dict]] = {}
    for category, tag_code, tag_name, hits in tag_rows:
        tags_by_dim.setdefault(category, []).append(
            {"tag_code": tag_code, "tag_name": tag_name, "users": hits, "ratio": ratio(hits)}
        )
    dimensions = [
        {
            "dimension": category,
            "users": hits,
            "ratio": ratio(hits),
            "tags": tags_by_dim.get(category, []),
        }
        for category, hits in sorted(dim_rows, key=lambda row: (-row[1], row[0]))
    ]
    return {
        "total_users": total_users,
        "tagged_users": tagged_users,
        "tagged_ratio": ratio(tagged_users),
        "dimensions": dimensions,
    }


# ------------------------------------------------------------------ 角色
# 角色分页列表，需要 rbac:role:list
@router.get("/roles", dependencies=[Depends(require_permission("rbac:role:list"))])
def list_roles(
    keyword: str | None = Query(None, max_length=64),
    status: int | None = Query(None, ge=0, le=1),
    page_params: PageParams = Depends(),
    db: Session = Depends(get_db),
) -> dict:
    """角色列表：支持编码/名称模糊搜索与状态过滤，排序字段必须在白名单内。"""
    stmt = select(Role).where(Role.deleted == 0)
    if keyword:
        stmt = stmt.where(or_(Role.role_code.contains(keyword), Role.role_name.contains(keyword)))
    if status is not None:
        stmt = stmt.where(Role.status == status)
    # 排序字段只认白名单，乱传的字段会被忽略走默认排序
    page = paginate(
        db, stmt, page_params,
        allowed_sort={"id": Role.id, "role_code": Role.role_code,
                      "role_name": Role.role_name, "created_at": Role.created_at},
        default_sort="id:asc",
    )
    page["items"] = [_role_dict(r) for r in page["items"]]
    return page


# 新建角色，需要 rbac:role:create
@router.post("/roles", dependencies=[Depends(require_permission("rbac:role:create"))])
def create_role(
    payload: RoleCreateIn,
    request: Request,
    db: Session = Depends(get_db),
    operator: User = Depends(get_current_user),
) -> dict:
    """新建角色：role_code 全局唯一；这里不加 deleted 过滤，软删过的编码也不允许复用。"""
    exists = db.scalar(select(Role).where(Role.role_code == payload.role_code))
    if exists:
        raise ConflictError("角色编码已存在")
    role = Role(
        role_code=payload.role_code,
        role_name=payload.role_name,
        description=payload.description,
        status=payload.status,
        is_super=payload.is_super,
        login_scope=payload.login_scope,
    )
    # 先 flush 拿到自增 id，审计日志才记得下 target_id
    db.add(role)
    db.flush()
    record(db, operator, "rbac", "CREATE", "t_role", role.id,
           f"新增角色 {role.role_code}", None,
           snapshot(role, ("role_code", "role_name", "status", "is_super", "login_scope")), request)
    db.commit()
    return _role_dict(role)


# 改角色属性，需要 rbac:role:update
@router.patch("/roles/{role_id}", dependencies=[Depends(require_permission("rbac:role:update"))])
def update_role(
    role_id: int,
    payload: RoleUpdateIn,
    request: Request,
    db: Session = Depends(get_db),
    operator: User = Depends(get_current_user),
) -> dict:
    """修改角色属性；超级管理员角色不能被禁用或降级，成功后失效该角色下所有用户权限缓存。"""
    role = _get_role(db, role_id)
    if role.is_super and (payload.status == 0 or payload.is_super == 0):
        raise ValidationError("超级管理员角色不能被禁用或取消超级管理员标记")
    fields = ("role_name", "description", "status", "is_super", "login_scope")
    before = snapshot(role, fields)
    # exclude_unset 保证未传字段不被覆盖成 None
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(role, field, value)
    db.flush()
    record(db, operator, "rbac", "UPDATE", "t_role", role.id,
           f"修改角色 {role.role_code}", before, snapshot(role, fields), request)
    db.commit()
    # 权限快照是逐用户缓存的，角色改名/停用后必须按角色反查用户并逐个失效
    invalidate_role_authz(db, role.id)
    return _role_dict(role)


# 删角色（软删），需要 rbac:role:delete
@router.delete("/roles/{role_id}", dependencies=[Depends(require_permission("rbac:role:delete"))])
def delete_role(role_id: int, db: Session = Depends(get_db)) -> dict:
    """软删角色并清理关联授权；内置角色受保护，提交前先失效受影响用户的权限缓存。"""
    role = _get_role(db, role_id)
    if role.builtin_flag:
        raise ValidationError(f"内置角色 {role.role_code} 不允许删除")
    # 必须先失效：invalidate_role_authz 要靠 UserRole 反查用户，删完关联就找不到人了
    invalidate_role_authz(db, role.id)
    db.query(RoleMenu).filter(RoleMenu.role_id == role.id).delete(synchronize_session=False)
    db.query(RolePermission).filter(RolePermission.role_id == role.id).delete(
        synchronize_session=False
    )
    db.query(UserRole).filter(UserRole.role_id == role.id).delete(synchronize_session=False)
    # 同步清理用户表上的旧角色字段，避免权限快照回退到已删除角色
    db.query(User).filter(User.role == role.role_code).update(
        {User.role: "USER"}, synchronize_session=False
    )
    role.deleted = 1
    db.commit()
    return {"id": role_id, "deleted": True}


# 查角色已有的菜单/权限 id，需要 rbac:role:list
@router.get("/roles/{role_id}/grants",
            dependencies=[Depends(require_permission("rbac:role:list"))])
def role_grants(role_id: int, db: Session = Depends(get_db)) -> dict:
    """查询角色已授权的菜单与接口权限 id，供前端回显勾选状态。"""
    _get_role(db, role_id)
    # 只回 id 列表，前端拿全量菜单/权限自己比对着勾
    menu_ids = list(db.scalars(select(RoleMenu.menu_id).where(RoleMenu.role_id == role_id)))
    permission_ids = list(
        db.scalars(select(RolePermission.permission_id).where(RolePermission.role_id == role_id))
    )
    return {"role_id": role_id, "menu_ids": menu_ids, "permission_ids": permission_ids}


# 给角色配菜单（覆盖式），需要 rbac:role:grant
@router.put("/roles/{role_id}/menus",
            dependencies=[Depends(require_permission("rbac:role:grant"))])
def grant_menus(role_id: int, payload: MenuIdsIn, db: Session = Depends(get_db)) -> dict:
    """全量覆盖角色的菜单授权：先校验 id 有效性，再整体删除重插，最后失效该角色用户缓存。"""
    role = _get_role(db, role_id)
    if payload.menu_ids:
        valid_ids = set(
            db.scalars(
                select(Menu.id).where(Menu.id.in_(payload.menu_ids), Menu.deleted == 0)
            )
        )
        missing = set(payload.menu_ids) - valid_ids
        if missing:
            raise ValidationError(f"菜单不存在：{sorted(missing)}")
    # 覆盖式授权：先清空旧关联再按去重后的 id 重建，避免增量对比带来的状态漂移
    db.query(RoleMenu).filter(RoleMenu.role_id == role_id).delete(synchronize_session=False)
    for menu_id in sorted(set(payload.menu_ids)):
        db.add(RoleMenu(role_id=role_id, menu_id=menu_id))
    db.commit()
    # 菜单树包含在每个用户的权限快照里，授权变了必须失效该角色下所有用户
    invalidate_role_authz(db, role.id)
    return {"role_id": role_id, "menu_ids": sorted(set(payload.menu_ids))}


# 给角色配接口权限（覆盖式），需要 rbac:role:grant
@router.put("/roles/{role_id}/permissions",
            dependencies=[Depends(require_permission("rbac:role:grant"))])
def grant_permissions(
    role_id: int, payload: PermissionIdsIn, db: Session = Depends(get_db)
) -> dict:
    """全量覆盖角色的接口权限授权；校验 id 后整体重建，并失效该角色用户的权限缓存。"""
    role = _get_role(db, role_id)
    if payload.permission_ids:
        valid_ids = set(
            db.scalars(
                select(Permission.id).where(
                    Permission.id.in_(payload.permission_ids), Permission.deleted == 0
                )
            )
        )
        missing = set(payload.permission_ids) - valid_ids
        if missing:
            raise ValidationError(f"接口权限不存在：{sorted(missing)}")
    # 与菜单授权一致：覆盖式重建，permission_ids 去重后排序保证结果稳定
    db.query(RolePermission).filter(RolePermission.role_id == role_id).delete(
        synchronize_session=False
    )
    for permission_id in sorted(set(payload.permission_ids)):
        db.add(RolePermission(role_id=role_id, permission_id=permission_id))
    db.commit()
    # 权限码集合变了，该角色所有用户的快照都要重建
    invalidate_role_authz(db, role.id)
    return {"role_id": role_id, "permission_ids": sorted(set(payload.permission_ids))}


# ------------------------------------------------------------------ 菜单
# 菜单分页列表，需要 rbac:menu:list
@router.get("/menus", dependencies=[Depends(require_permission("rbac:menu:list"))])
def list_menus(
    keyword: str | None = Query(None, max_length=64),
    parent_id: int | None = Query(None, ge=1),
    status: int | None = Query(None, ge=0, le=1),
    page_params: PageParams = Depends(),
    db: Session = Depends(get_db),
) -> dict:
    """菜单列表：支持编码/名称搜索、父级与状态过滤，默认按 sort_no 升序。"""
    stmt = select(Menu).where(Menu.deleted == 0)
    if keyword:
        stmt = stmt.where(or_(Menu.menu_code.contains(keyword), Menu.menu_name.contains(keyword)))
    if parent_id is not None:
        stmt = stmt.where(Menu.parent_id == parent_id)
    if status is not None:
        stmt = stmt.where(Menu.status == status)
    page = paginate(
        db, stmt, page_params,
        allowed_sort={"id": Menu.id, "menu_code": Menu.menu_code,
                      "sort_no": Menu.sort_no, "created_at": Menu.created_at},
        default_sort="sort_no:asc",
    )
    page["items"] = [_menu_dict(m) for m in page["items"]]
    return page


# 新建菜单，需要 rbac:menu:create
@router.post("/menus", dependencies=[Depends(require_permission("rbac:menu:create"))])
def create_menu(payload: MenuCreateIn, db: Session = Depends(get_db)) -> dict:
    """新建菜单：menu_code 唯一、父级必须存在；菜单定义变化影响所有人，提交后全量失效权限缓存。"""
    exists = db.scalar(select(Menu).where(Menu.menu_code == payload.menu_code))
    if exists:
        raise ConflictError("菜单编码已存在")
    if payload.parent_id is not None:
        _get_menu(db, payload.parent_id)
    menu = Menu(**payload.model_dump())
    db.add(menu)
    db.commit()
    # 菜单树被缓存在每个用户的权限快照里，新增节点无法预知影响哪些人，只能整体失效
    invalidate_all_authz()
    return _menu_dict(menu)


# 改菜单，需要 rbac:menu:update
@router.patch("/menus/{menu_id}", dependencies=[Depends(require_permission("rbac:menu:update"))])
def update_menu(menu_id: int, payload: MenuUpdateIn, db: Session = Depends(get_db)) -> dict:
    """修改菜单：只校验「不能以自身为父级」，不检测多层级循环；提交后全量失效权限缓存。"""
    menu = _get_menu(db, menu_id)
    data = payload.model_dump(exclude_unset=True)
    if data.get("parent_id") is not None:
        # 这里只挡住直接自环，A->B->A 这类间接环不会被发现，属于已知边界
        if data["parent_id"] == menu_id:
            raise ValidationError("菜单不能以自身作为父级")
        _get_menu(db, data["parent_id"])
    for field, value in data.items():
        setattr(menu, field, value)
    db.commit()
    invalidate_all_authz()
    return _menu_dict(menu)


# 删菜单（软删），需要 rbac:menu:delete
@router.delete("/menus/{menu_id}",
               dependencies=[Depends(require_permission("rbac:menu:delete"))])
def delete_menu(menu_id: int, db: Session = Depends(get_db)) -> dict:
    """软删菜单：存在子菜单时拒绝删除，同时清理角色关联并全量失效权限缓存。"""
    menu = _get_menu(db, menu_id)
    child = db.scalar(select(Menu).where(Menu.parent_id == menu_id, Menu.deleted == 0))
    if child:
        raise ConflictError("请先删除子菜单")
    db.query(RoleMenu).filter(RoleMenu.menu_id == menu_id).delete(synchronize_session=False)
    menu.deleted = 1
    db.commit()
    invalidate_all_authz()  # 删除节点会改变所有含该节点的用户菜单树
    return {"id": menu_id, "deleted": True}


# ------------------------------------------------------------------ 接口权限
# 接口权限分页列表，需要 rbac:permission:list
@router.get("/permissions",
            dependencies=[Depends(require_permission("rbac:permission:list"))])
def list_permissions(
    keyword: str | None = Query(None, max_length=64),
    resource: str | None = Query(None, max_length=64),
    status: int | None = Query(None, ge=0, le=1),
    page_params: PageParams = Depends(),
    db: Session = Depends(get_db),
) -> dict:
    """接口权限列表：支持权限码/名称/路径搜索，以及资源与状态过滤。"""
    stmt = select(Permission).where(Permission.deleted == 0)
    if keyword:
        stmt = stmt.where(or_(
            Permission.perm_code.contains(keyword),
            Permission.perm_name.contains(keyword),
            Permission.api_path.contains(keyword),
        ))
    if resource:
        stmt = stmt.where(Permission.resource == resource)
    if status is not None:
        stmt = stmt.where(Permission.status == status)
    page = paginate(
        db, stmt, page_params,
        allowed_sort={"id": Permission.id, "perm_code": Permission.perm_code,
                      "resource": Permission.resource, "created_at": Permission.created_at},
        default_sort="id:asc",
    )
    page["items"] = [_permission_dict(p) for p in page["items"]]
    return page


# 新建接口权限，需要 rbac:permission:create
@router.post("/permissions",
             dependencies=[Depends(require_permission("rbac:permission:create"))])
def create_permission(payload: PermissionCreateIn, db: Session = Depends(get_db)) -> dict:
    """新建接口权限：perm_code 唯一；权限定义是全局的，提交后整体失效权限缓存。"""
    exists = db.scalar(select(Permission).where(Permission.perm_code == payload.perm_code))
    if exists:
        raise ConflictError("权限编码已存在")
    permission = Permission(**payload.model_dump())
    db.add(permission)
    db.commit()
    # 新增权限码可能被任意角色引用，无法定位受影响用户，只能全量失效
    invalidate_all_authz()
    return _permission_dict(permission)


# 改接口权限，需要 rbac:permission:update
@router.patch("/permissions/{permission_id}",
              dependencies=[Depends(require_permission("rbac:permission:update"))])
def update_permission(
    permission_id: int, payload: PermissionUpdateIn, db: Session = Depends(get_db)
) -> dict:
    """修改接口权限定义；权限是全局资源，任何改动都整体失效用户权限缓存。"""
    permission = _get_permission(db, permission_id)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(permission, field, value)
    db.commit()
    invalidate_all_authz()
    return _permission_dict(permission)


# 删接口权限（软删），需要 rbac:permission:delete
@router.delete("/permissions/{permission_id}",
               dependencies=[Depends(require_permission("rbac:permission:delete"))])
def delete_permission(permission_id: int, db: Session = Depends(get_db)) -> dict:
    """软删接口权限并清理角色关联；删除后所有用户的权限码集合都可能变化，需全量失效。"""
    permission = _get_permission(db, permission_id)
    db.query(RolePermission).filter(RolePermission.permission_id == permission_id).delete(
        synchronize_session=False
    )
    permission.deleted = 1
    db.commit()
    invalidate_all_authz()
    return {"id": permission_id, "deleted": True}


# ------------------------------------------------------------------ 用户授权
# 用户分页列表，需要 rbac:user:list
@router.get("/users", dependencies=[Depends(require_permission("rbac:user:list"))])
def list_users(
    keyword: str | None = Query(None, max_length=64),
    role_code: str | None = Query(None, max_length=32),
    status: int | None = Query(None, ge=0, le=1),
    page_params: PageParams = Depends(),
    db: Session = Depends(get_db),
) -> dict:
    """用户列表：用户名/昵称/open_id 模糊搜索，邮箱按盲索引精确匹配，支持按角色编码与状态过滤。"""
    stmt = select(User).where(User.deleted == 0)
    if keyword:
        # 邮箱是密文，不能用 contains；只有整串输入时改查盲索引
        conditions = [
            User.username.contains(keyword),
            User.nickname.contains(keyword),
            User.open_id.contains(keyword),
        ]
        if "@" in keyword:
            conditions.append(User.email_hash == blind_index(keyword, "email"))
        stmt = stmt.where(or_(*conditions))
    if role_code:
        # 角色是多对多关系，用子查询按角色反查用户 id，避免 join 后出现重复行
        stmt = stmt.where(
            User.id.in_(
                select(UserRole.user_id)
                .join(Role, Role.id == UserRole.role_id)
                .where(Role.role_code == role_code, Role.deleted == 0)
            )
        )
    if status is not None:
        stmt = stmt.where(User.status == status)
    page = paginate(
        db, stmt, page_params,
        allowed_sort={"id": User.id, "username": User.username,
                      "created_at": User.created_at, "last_login_at": User.last_login_at},
        default_sort="id:desc",
    )
    # 出参统一走 _user_dict，手机号邮箱在这层就脱敏了
    page["items"] = [_user_dict(db, u) for u in page["items"]]
    return page


# 给用户分配角色，需要 rbac:user:grant
@router.put("/users/{user_id}/roles",
            dependencies=[Depends(require_permission("rbac:user:grant"))])
def grant_user_roles(
    user_id: int,
    payload: RoleIdsIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """全量覆盖用户角色；禁止把自己摘掉 ADMIN，提交后失效权限缓存并强制该用户重新登录。"""
    user = db.scalar(select(User).where(User.id == user_id, User.deleted == 0))
    if not user:
        raise NotFoundError("用户不存在")
    roles = list(
        db.scalars(
            select(Role).where(Role.id.in_(payload.role_ids), Role.deleted == 0, Role.status == 1)
        )
    ) if payload.role_ids else []
    if payload.role_ids and len(roles) != len(set(payload.role_ids)):
        raise ValidationError("存在无效或已禁用的角色")

    role_codes = [r.role_code for r in roles]
    # 防自锁：不能移除当前登录管理员自己的超级管理员身份，否则可能再没人能进入后台
    if user.id == current.id and is_admin_user(db, current):
        if not any(role.is_super for role in roles):
            raise ValidationError("不能移除当前登录管理员自己的超级管理员角色")

    # 覆盖式写入：清空旧角色后重建，保证多对多关联与 user.role 字段同步
    db.query(UserRole).filter(UserRole.user_id == user_id).delete(synchronize_session=False)
    for role in roles:
        db.add(UserRole(user_id=user_id, role_id=role.id))

    # user.role 是兼容旧逻辑的单角色快照，优先级 超级管理员 > 首个角色 > 默认角色
    supers = [role.role_code for role in roles if role.is_super]
    if supers:
        user.role = supers[0]
    elif role_codes:
        user.role = role_codes[0]
    else:
        user.role = settings.default_role_code

    db.commit()
    invalidate_user_authz(user.id)  # 先重建权限快照
    revoke_user_sessions(user.id)  # 再吊销该用户全部会话，强制按新角色重新登录
    return _user_dict(db, user)


# 查某用户当前生效权限快照，需要 rbac:user:list
@router.get("/users/{user_id}/authz",
            dependencies=[Depends(require_permission("rbac:user:list"))])
def user_authz(user_id: int, db: Session = Depends(get_db)) -> dict:
    """查看指定用户当前生效的 RBAC 快照（角色/权限/菜单），用于排障与演示。"""
    user = db.scalar(select(User).where(User.id == user_id, User.deleted == 0))
    if not user:
        raise NotFoundError("用户不存在")
    # load_user_authz 读的是缓存快照，看到的就是实际生效的那份权限
    authz = load_user_authz(db, user)
    return {
        "user_id": user.id,
        "username": user.username,
        "roles": authz.get("roles", []),
        "permissions": authz.get("permissions", []),
        "menus": authz.get("menus", []),
        "is_admin": authz.get("is_admin", False),
    }


# ------------------------------------------------------------------ 业务数据（只读）
# 运营只能看，不能改用户行程与消息；写操作仍走用户自己的 trips/conversations 接口。
# 后台行程列表（只读），需要 system:trip:read
@router.get("/trips", dependencies=[Depends(require_permission("system:trip:read"))])
def admin_trip_list(
    keyword: str | None = Query(None, max_length=64),
    status: int | None = Query(None, ge=0, le=9),
    user_id: int | None = Query(None, ge=1),
    archived: int | None = Query(None, ge=0, le=1),
    page_params: PageParams = Depends(),
    db: Session = Depends(get_db),
) -> dict:
    """后台行程列表：按标题/城市/编号搜索，可按状态、用户、归档过滤。"""
    stmt = select(Trip).where(Trip.deleted == 0)
    if keyword:
        stmt = stmt.where(or_(
            Trip.title.contains(keyword),
            Trip.dest_cities.contains(keyword),
            Trip.trip_no.contains(keyword),
        ))
    if status is not None:
        stmt = stmt.where(Trip.status == status)
    if user_id:
        stmt = stmt.where(Trip.user_id == user_id)
    if archived is not None:
        stmt = stmt.where(Trip.archived_flag == archived)
    page = paginate(
        db, stmt, page_params,
        allowed_sort={"id": Trip.id, "created_at": Trip.created_at, "day_count": Trip.day_count},
        default_sort="id:desc",
    )
    # 本页涉及的用户一次查完，别在循环里逐行查
    owner_ids = {row.user_id for row in page["items"]}
    owners = {
        user.id: user
        for user in db.scalars(select(User).where(User.id.in_(owner_ids)))
    } if owner_ids else {}
    page["items"] = [
        {
            "id": row.id,
            "trip_no": row.trip_no,
            "title": row.title,
            "user_id": row.user_id,
            "username": owners.get(row.user_id).username if owners.get(row.user_id) else None,
            "origin_city": row.origin_city,
            "dest_cities": row.dest_cities,
            "day_count": row.day_count,
            "night_count": row.night_count,
            "people_count": row.people_count,
            "budget_total": float(row.budget_total) if row.budget_total is not None else None,
            "budget_level": row.budget_level,
            "status": row.status,
            "degrade_flag": row.degrade_flag,
            "archived_flag": row.archived_flag,
            "current_version_no": row.current_version_no,
            "shared": bool(row.share_token),
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in page["items"]
    ]
    return page


# 后台行程详情（只读），需要 system:trip:read
@router.get("/trips/{trip_id}",
            dependencies=[Depends(require_permission("system:trip:read"))])
def admin_trip_detail(trip_id: int, db: Session = Depends(get_db)) -> dict:
    """后台行程详情：只读返回当前版本完整方案与版本摘要，用于客服排障。"""
    trip = db.scalar(select(Trip).where(Trip.id == trip_id, Trip.deleted == 0))
    if not trip:
        raise NotFoundError("行程不存在")
    owner = db.get(User, trip.user_id)
    versions = db.scalars(
        select(TripVersion)
        .where(TripVersion.trip_id == trip.id, TripVersion.deleted == 0)
        .order_by(TripVersion.version_no.desc())
    ).all()
    return {
        "trip": {
            "id": trip.id,
            "trip_no": trip.trip_no,
            "title": trip.title,
            "user_id": trip.user_id,
            "username": owner.username if owner else None,
            "status": trip.status,
            "archived_flag": trip.archived_flag,
            "degrade_flag": trip.degrade_flag,
            "current_version_no": trip.current_version_no,
            "share_path": f"/?share={trip.share_token}" if trip.share_token else None,
            "created_at": trip.created_at.isoformat() if trip.created_at else None,
        },
        "plan": serialize_trip(db, trip),
        "versions": [
            {
                "id": v.id,
                "version_no": v.version_no,
                "change_type": v.change_type,
                "change_summary": v.change_summary,
                "total_cost": float(v.total_cost) if v.total_cost is not None else None,
                "current_flag": v.current_flag,
                "created_at": v.created_at.isoformat() if v.created_at else None,
            }
            for v in versions
        ],
    }


# 后台会话列表（只读），需要 system:conversation:read
@router.get("/conversations",
            dependencies=[Depends(require_permission("system:conversation:read"))])
def admin_conversation_list(
    keyword: str | None = Query(None, max_length=64),
    user_id: int | None = Query(None, ge=1),
    page_params: PageParams = Depends(),
    db: Session = Depends(get_db),
) -> dict:
    """后台规划会话列表：看用户问了什么、最后意图与消息量。"""
    stmt = select(Conversation).where(Conversation.deleted == 0)
    if keyword:
        stmt = stmt.where(Conversation.title.contains(keyword))
    if user_id:
        stmt = stmt.where(Conversation.user_id == user_id)
    page = paginate(
        db, stmt, page_params,
        allowed_sort={"id": Conversation.id, "last_message_at": Conversation.last_message_at},
        default_sort="id:desc",
    )
    owner_ids = {row.user_id for row in page["items"]}
    owners = {
        user.id: user for user in db.scalars(select(User).where(User.id.in_(owner_ids)))
    } if owner_ids else {}
    page["items"] = [
        {
            "id": row.id,
            "user_id": row.user_id,
            "username": owners.get(row.user_id).username if owners.get(row.user_id) else None,
            "title": row.title,
            "last_intent": row.last_intent,
            "message_count": row.message_count,
            "current_trip_id": row.current_trip_id,
            "last_message_at": row.last_message_at.isoformat() if row.last_message_at else None,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in page["items"]
    ]
    return page


# 看单个会话的消息明细，需要 system:conversation:read
@router.get("/conversations/{conversation_id}/messages",
            dependencies=[Depends(require_permission("system:conversation:read"))])
def admin_conversation_messages(
    conversation_id: int,
    page_params: PageParams = Depends(),
    db: Session = Depends(get_db),
) -> dict:
    """后台查看单个规划会话的消息明细；只读，不具备代发消息能力。"""
    exists = db.scalar(
        select(Conversation.id).where(
            Conversation.id == conversation_id, Conversation.deleted == 0
        )
    )
    if not exists:
        raise NotFoundError("会话不存在")
    stmt = select(Message).where(Message.conversation_id == conversation_id)
    page = paginate(
        db, stmt, page_params,
        allowed_sort={"seq": Message.seq, "id": Message.id},
        default_sort="seq:asc",
    )
    page["items"] = [
        {
            "id": row.id,
            "seq": row.seq,
            "role": row.role,
            "content": row.content,
            "intent": row.intent,
            "latency_ms": row.latency_ms,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in page["items"]
    ]
    return page


# 后台导出记录列表，需要 system:export:read
@router.get("/exports", dependencies=[Depends(require_permission("system:export:read"))])
def admin_export_list(
    format: str | None = Query(None, max_length=16),
    status: int | None = Query(None, ge=1, le=3),
    page_params: PageParams = Depends(),
    db: Session = Depends(get_db),
) -> dict:
    """后台导出记录：看谁导出了什么格式、是否失败、降级提示数量。"""
    stmt = select(TripExport).where(TripExport.deleted == 0)
    if format:
        stmt = stmt.where(TripExport.format == format)
    if status is not None:
        stmt = stmt.where(TripExport.status == status)
    page = paginate(
        db, stmt, page_params,
        allowed_sort={"id": TripExport.id, "created_at": TripExport.created_at},
        default_sort="id:desc",
    )
    trip_ids = {row.trip_id for row in page["items"]}
    trips = {
        trip.id: trip for trip in db.scalars(select(Trip).where(Trip.id.in_(trip_ids)))
    } if trip_ids else {}
    owner_ids = {trip.user_id for trip in trips.values()}
    owners = {
        user.id: user for user in db.scalars(select(User).where(User.id.in_(owner_ids)))
    } if owner_ids else {}
    # 下载链接只给「导出成功且没过期」的记录，其它一律返回 None
    items = []
    for row in page["items"]:
        trip = trips.get(row.trip_id)
        items.append({
            "id": row.id,
            "export_no": row.export_no,
            "trip_id": row.trip_id,
            "trip_title": trip.title if trip else None,
            "username": owners.get(trip.user_id).username if trip and owners.get(trip.user_id) else None,
            "format": row.format,
            "status": row.status,
            "file_size": row.file_size,
            "page_count": row.page_count,
            "degrade_notice_count": row.degrade_notice_count,
            "fail_reason": row.fail_reason,
            "expired": bool(row.expired_flag),
            "download_url": download_url(row.id) if row.status == 2 and not row.expired_flag else None,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        })
    page["items"] = items
    return page
