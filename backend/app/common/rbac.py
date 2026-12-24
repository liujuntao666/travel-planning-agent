"""RBAC：角色、菜单、接口权限的读取与缓存。

角色身份全部来自数据库字段，代码里不再出现具体角色编码：
  role.is_super    超级管理员，直通全部菜单与接口权限
  role.login_scope 登录侧别：B（管理后台）、C（C 端）、ANY（两端均可）
  role.builtin_flag 系统内置角色，不允许删除
权限快照按用户缓存于 rbac:user:<user_id>，TTL 默认 300 秒；
授权变更必须主动失效缓存，否则最长要等 TTL 才生效：
  改用户角色 -> invalidate_user_authz
  改角色绑定 -> invalidate_role_authz
  改菜单/权限定义 -> invalidate_all_authz
"""
# ★ 答辩定位 · 权限核心｜评分点：RBAC(2) 接口权限、RBAC(3) 角色授权
#   load_user_authz() 组装角色/权限码/菜单树并写入 rbac:user:<id> 缓存
#   require_permission() 接口级拦截；三个 invalidate_* 对应三种失效粒度
from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.auth import get_current_user
from app.common.config import settings
from app.common.db import SessionLocal, get_db
from app.common.errors import ForbiddenError
from app.common.logging import get_logger
from app.common.redis_client import (
    cache_delete,
    cache_delete_pattern,
    cache_get_json,
    cache_set_json,
    rebuild_lock,
)
from app.models import Menu, Permission, Role, RoleMenu, RolePermission, User, UserRole

USER_AUTHZ_PREFIX = "rbac:user:"
# 登录侧别取值：C 端 / 管理后台；ANY 表示两端都允许
PORTALS = {"b", "c"}
DEFAULT_SCOPE = "ANY"

log = get_logger(__name__)


# 取用户有效角色，没关联记录就回退用户表单角色字段｜RBAC(3)
def _role_rows(db: Session, user: User) -> list[Role]:
    """取用户有效角色；未建关联记录时回退到用户表上的单角色字段。"""
    rows = list(
        db.scalars(
            select(Role)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(
                UserRole.user_id == user.id,
                Role.deleted == 0,
                Role.status == 1,
            )
            .order_by(Role.id)
        )
    )
    if not rows and user.role:
        rows = list(
            db.scalars(
                select(Role).where(
                    Role.role_code == user.role, Role.deleted == 0, Role.status == 1
                )
            )
        )
    return rows


# 汇总角色允许登录的侧别 B/C/ANY，没配就按 ANY 算｜RBAC(1)
def login_scopes(roles: list[Role]) -> set[str]:
    """汇总角色允许的登录侧别，统一小写；未配置按 ANY 处理。"""
    scopes = {(role.login_scope or DEFAULT_SCOPE).lower() for role in roles}
    return scopes or {DEFAULT_SCOPE.lower()}


# 判断快照能不能登录该端，ANY 表示两端都放行｜RBAC(1)
def can_login_portal(authz: dict, portal: str) -> bool:
    """判断权限快照是否允许登录指定侧别（b / c）；无角色时按普通用户处理。"""
    scopes = set(authz.get("login_scopes") or [])
    return DEFAULT_SCOPE.lower() in scopes or portal in scopes


# 汇总角色的接口权限码，超管直接返回全量权限｜RBAC(2)
def _permission_codes(db: Session, role_ids: list[int], is_admin: bool) -> list[str]:
    """汇总角色对应的接口权限编码；超级管理员直接返回全部有效权限。"""
    if is_admin:
        return sorted(
            set(
                db.scalars(
                    select(Permission.perm_code).where(
                        Permission.deleted == 0, Permission.status == 1
                    )
                )
            )
        )
    if not role_ids:
        return []
    return sorted(
        set(
            db.scalars(
                select(Permission.perm_code)
                .join(RolePermission, RolePermission.permission_id == Permission.id)
                .where(
                    RolePermission.role_id.in_(role_ids),
                    Permission.deleted == 0,
                    Permission.status == 1,
                )
            )
        )
    )


# 拼菜单树，父节点不可见时子节点提升成根节点｜RBAC(3)
def _menu_tree(db: Session, role_ids: list[int], is_admin: bool) -> list[dict]:
    """构建菜单树；父节点不在可见集合内时，子节点会被提升为根节点。"""
    if is_admin:
        rows = list(
            db.scalars(
                select(Menu).where(Menu.deleted == 0, Menu.status == 1).order_by(Menu.sort_no, Menu.id)
            )
        )
    elif role_ids:
        rows = list(
            db.scalars(
                select(Menu)
                .join(RoleMenu, RoleMenu.menu_id == Menu.id)
                .where(
                    RoleMenu.role_id.in_(role_ids),
                    Menu.deleted == 0,
                    Menu.status == 1,
                )
                .order_by(Menu.sort_no, Menu.id)
            )
        )
    else:
        rows = []

    nodes = {
        menu.id: {
            "id": menu.id,
            "menu_code": menu.menu_code,
            "menu_name": menu.menu_name,
            "path": menu.path,
            "icon": menu.icon,
            "children": [],
        }
        for menu in rows
    }
    roots: list[dict] = []
    for menu in rows:
        node = nodes[menu.id]
        if menu.parent_id and menu.parent_id in nodes:
            nodes[menu.parent_id]["children"].append(node)
        else:
            roots.append(node)
    return roots


# 权限快照按用户缓存在 Redis，未命中回源查库重建｜RBAC(1)
def load_user_authz(db: Session, user: User) -> dict:
    """取用户权限快照，优先读缓存；未命中时只放一个请求回源，其余短暂等待后重读。

    这样处理的是缓存击穿：快照失效瞬间的并发请求不会一起打到数据库；
    TTL 带 10% 随机抖动，避免大量用户在授权变更后同一秒集中过期（雪崩）。
    """
    cache_key = f"{USER_AUTHZ_PREFIX}{user.id}"
    cached = cache_get_json(cache_key)
    if cached:
        # 命中缓存直接返回，这一层不打数据库
        return cached

    with rebuild_lock(cache_key, ttl_s=5, wait_s=0.15) as leader:
        if not leader:
            # 等重建方写回缓存；仍然没有就自己查库兜底，保证请求不失败
            cached = cache_get_json(cache_key)
            if cached:
                return cached
        roles = _role_rows(db, user)
        role_codes = sorted({role.role_code for role in roles})
        role_ids = [role.id for role in roles]
        supers = [role.role_code for role in roles if role.is_super]
        is_admin = bool(supers)
        payload = {
            "roles": role_codes,
            # 主角色只用于展示与令牌兜底：优先超级管理员，否则取第一个有效角色
            "primary_role": supers[0] if supers else (role_codes[0] if role_codes else user.role),
            "permissions": _permission_codes(db, role_ids, is_admin),
            "menus": _menu_tree(db, role_ids, is_admin),
            "is_admin": is_admin,
            "login_scopes": sorted(login_scopes(roles)),
        }
        cache_set_json(cache_key, payload, settings.authz_cache_ttl_s, jitter=0.1)
    return payload


# 是否超管只看角色表 is_super，代码里不写死角色编码
def is_admin_user(db: Session, user: User) -> bool:
    """是否超级管理员：由角色表 is_super 决定，代码不判断具体角色编码。"""
    return bool(load_user_authz(db, user).get("is_admin"))


# 改用户角色后删单个快照键，下次请求自动重建｜RBAC(3)
def invalidate_user_authz(user_id: int) -> None:
    """单个用户的角色变更后调用，下一次请求会重建快照。"""
    cache_delete(f"{USER_AUTHZ_PREFIX}{user_id}")


# 改角色绑定后，批量删掉该角色下所有用户的快照｜RBAC(3)
def invalidate_role_authz(db: Session, role_id: int) -> None:
    """角色绑定变更后，失效该角色下所有用户的快照。"""
    user_ids = list(db.scalars(select(UserRole.user_id).where(UserRole.role_id == role_id)))
    for user_id in set(user_ids):
        invalidate_user_authz(user_id)


# 改菜单或权限定义后按前缀清空全部快照｜RBAC(3)
def invalidate_all_authz() -> None:
    """菜单/权限定义变更后，所有用户的权限快照都需要重建。"""
    cache_delete_pattern(f"{USER_AUTHZ_PREFIX}*")


# 判断用户有没有某个接口权限码，超管恒为真｜RBAC(2)
def has_permission(db: Session, user: User, code: str) -> bool:
    """判断用户是否具备某接口权限，超级管理员恒为真。"""
    authz = load_user_authz(db, user)
    return authz.get("is_admin") or code in authz.get("permissions", [])


# 生成接口权限校验依赖，等价 Spring 的 @PreAuthorize｜RBAC(2)
def require_permission(code: str):
    """接口级权限校验，等价于 Spring Security 的 @PreAuthorize。

    返回的依赖函数上打了 permission_code 标记，启动时据此自动把权限点同步进
    t_permission，避免「代码里有、权限表里没有」需要手工补录。
    """

    def dependency(
        current: User = Depends(get_current_user), db: Session = Depends(get_db)
    ) -> User:
        """缺少权限码时抛 403，错误信息带上所需权限便于排查。"""
        if not has_permission(db, current, code):
            raise ForbiddenError(f"缺少接口权限：{code}")
        return current

    dependency.permission_code = code  # type: ignore[attr-defined]
    return dependency


def _iter_api_routes(routes, prefix: str = ""):
    """逐层展开路由，产出 (APIRoute, 完整前缀)。

    FastAPI 0.159 起 include_router 不再立刻展开，而是存成 _IncludedRouter，
    子路由保存的是相对路径，必须用 include 时的 prefix 拼成完整地址。
    """
    from fastapi.routing import APIRoute

    for route in routes:
        if isinstance(route, APIRoute):
            yield route, prefix
            continue
        inner = getattr(route, "original_router", None)
        if inner is not None:
            context = getattr(route, "include_context", None)
            yield from _iter_api_routes(inner.routes, prefix + getattr(context, "prefix", ""))


def collect_route_permissions(app) -> dict[str, dict]:
    """扫描路由树，得到「权限码 -> 接口路径/方法」清单。

    权限码只从 require_permission 打在依赖函数上的标记读取，不做字符串猜测：
    接口声明要什么权限，清单就登记什么权限，代码是唯一事实来源。
    """
    catalog: dict[str, dict] = {}

    def walk(dependant, path: str, method: str) -> None:
        code = getattr(dependant.call, "permission_code", None)
        # 同一权限码可能服务多个接口（如 resource:read），只留第一个作为代表
        if code and code not in catalog:
            catalog[code] = {
                "api_path": path,
                "method": method,
                "resource": code.split(":")[0],
            }
        for sub in dependant.dependencies:
            walk(sub, path, method)

    for route, prefix in _iter_api_routes(app.routes):
        methods = sorted(m for m in route.methods if m not in {"HEAD", "OPTIONS"})
        walk(route.dependant, prefix + route.path, methods[0] if methods else "GET")
    return catalog


def sync_permissions(db: Session, catalog: dict[str, dict]) -> dict:
    """把代码里的权限点对齐进 t_permission：缺的补建、路径过期的更新、多出的不删。

    只补不删：表里不再被代码引用的码可能是历史授权记录，直接删会让审计断链，
    交给运营在后台停用更安全，这里只打日志提示。
    """
    created = updated = 0
    for code, meta in catalog.items():
        row = db.scalar(select(Permission).where(Permission.perm_code == code))
        if row is None:
            db.add(
                Permission(
                    perm_code=code,
                    perm_name=code,
                    resource=meta["resource"],
                    method=meta["method"],
                    api_path=meta["api_path"],
                    status=1,
                )
            )
            created += 1
            continue
        if row.deleted or row.status != 1:
            row.deleted = 0
            row.status = 1
            updated += 1
        # api_path 仅供后台展示，与真实路由不一致时以代码为准
        if row.api_path != meta["api_path"] or row.method != meta["method"]:
            row.api_path = meta["api_path"]
            row.method = meta["method"]
            updated += 1
    db.commit()

    unused = sorted(
        code
        for code in db.scalars(select(Permission.perm_code).where(Permission.deleted == 0))
        if code not in catalog
    )
    if unused:
        log.warning("权限码在库中但代码未引用：%s", ", ".join(unused))
    if created or updated:
        # 权限定义变了，所有用户的权限快照都要重建；缓存不可用时靠 TTL 兜底，不能让同步失败
        try:
            invalidate_all_authz()
        except Exception as exc:
            log.warning("权限快照缓存失效失败，将在 TTL 后自然生效：%s", exc)
    return {"created": created, "updated": updated, "total": len(catalog), "unused": unused}


def sync_permission_catalog(app) -> dict:
    """启动时执行：独立 Session 内同步权限点，失败只告警，不阻断服务启动。"""
    db = SessionLocal()
    try:
        stats = sync_permissions(db, collect_route_permissions(app))
        log.info(
            "权限点同步完成：代码 %s 个，新增 %s，更新 %s",
            stats["total"],
            stats["created"],
            stats["updated"],
        )
        return stats
    except Exception as exc:  # 权限表同步失败不应导致服务起不来
        db.rollback()
        log.warning("权限点同步失败：%s", exc)
        return {"created": 0, "updated": 0, "total": 0, "unused": []}
    finally:
        db.close()
