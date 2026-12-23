"""RBAC 种子数据：角色、菜单、接口权限与演示账号。

在应用启动时幂等执行：仅补齐缺失记录，不覆盖已有配置。
软删记录会被复活但字段保持原样，已改过的密码也不会被重置，
这样运营在后台调整的授权与口令不会因重启被覆盖。
"""
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.common.config import settings
from app.common.crypto import blind_index, encrypt
from app.common.db import SessionLocal
from app.common.logging import get_logger
from app.common.security import hash_password
from app.models import (
    AgentPersona,
    Menu,
    Permission,
    Role,
    RoleMenu,
    RolePermission,
    RouteTemplate,
    TagDict,
    User,
    UserRole,
)

log = get_logger(__name__)

# 规则打标使用的固定标签字典（category 即标签维度）
TAGS = [
    ("BUDGET_ECONOMY", "经济型预算", "预算", "人均预算 1500 元以内", 10),
    ("BUDGET_COMFORT", "舒适型预算", "预算", "人均预算 1500～3000 元", 11),
    ("BUDGET_LUXURY", "高端型预算", "预算", "人均预算 3000 元以上", 12),
    ("LENGTH_SHORT", "短途出行", "行程时长", "偏好 3 天以内", 20),
    ("LENGTH_MEDIUM", "中程出行", "行程时长", "偏好 4～6 天", 21),
    ("LENGTH_LONG", "长途出行", "行程时长", "偏好 7 天及以上", 22),
    ("STYLE_COMMON", "均衡节奏", "旅行风格", "兼顾观景与体验", 30),
    ("STYLE_RELAX", "休闲节奏", "旅行风格", "每日 1～2 个主点位", 31),
    ("STYLE_COUPLE", "情侣出游", "旅行风格", "偏好景观、街区与咖啡馆", 32),
    ("STYLE_FAMILY", "家庭出游", "旅行风格", "含午休，点位集中", 33),
    ("STYLE_KIDS", "亲子出游", "旅行风格", "亲子友好，安排午休", 34),
    ("STYLE_HIKE", "徒步偏好", "旅行风格", "自然线路优先", 35),
    ("STYLE_PHOTO", "摄影偏好", "旅行风格", "围绕日出日落机位排期", 36),
    ("STYLE_FOOD", "美食偏好", "旅行风格", "围绕市集与老字号", 37),
    ("ACTIVITY_HIGH", "高频使用", "活跃度", "近 30 天频繁规划或调整行程", 40),
    ("ACTIVITY_MEDIUM", "中频使用", "活跃度", "近 30 天有多次使用", 41),
    ("ACTIVITY_LOW", "低频使用", "活跃度", "近期使用较少", 42),
    ("EXPORT_PDF", "PDF 行程单", "导出偏好", "偏好导出 PDF 行程单", 50),
    ("EXPORT_LONG_IMAGE", "长图分享", "导出偏好", "偏好导出长图分享", 51),
    ("EXPORT_WECHAT_ARTICLE", "公众号文章", "导出偏好", "偏好导出公众号文章", 52),
]

# (角色编码, 名称, 描述, 是否超级管理员, 登录侧别, 是否内置)
# 这些只是初始化数据，运行期以 t_role 表为准，可在管理后台调整
ROLES = [
    ("ADMIN", "超级管理员", "拥有全部菜单与接口权限", 1, "B", 1),
    ("OPERATOR", "运营管理员", "可查看运营日志与业务数据", 0, "B", 1),
    ("USER", "普通用户", "旅行规划与行程编辑", 0, "C", 1),
]

MENUS = [
    ("chat", "旅行规划", None, "/chat", "chat", 1),
    ("trips", "我的行程", None, "/trips", "map", 2),
    ("tips", "出行锦囊", None, "/tips", "book", 3),
    ("admin", "系统管理", None, "/admin", "shield", 9),
    ("admin_screen", "数据大屏", "admin", "/admin/screen", "chart", 0),
    ("admin_roles", "角色权限", "admin", "/admin/roles", "users", 1),
    ("admin_menus", "菜单管理", "admin", "/admin/menus", "menu", 2),
    ("admin_permissions", "接口权限", "admin", "/admin/permissions", "key", 3),
    ("admin_users", "用户授权", "admin", "/admin/users", "user", 4),
    ("admin_trips", "行程管理", "admin", "/admin/trips", "map", 5),
    ("admin_conversations", "会话管理", "admin", "/admin/conversations", "chat", 6),
    ("admin_exports", "导出记录", "admin", "/admin/exports", "log", 7),
    ("admin_logs", "工具日志", "admin", "/admin/logs", "log", 8),
    ("admin_routes", "线路库", "admin", "/admin/routes", "map", 9),
    ("admin_personas", "话术风格", "admin", "/admin/personas", "chat", 10),
    ("admin_dicts", "字典管理", "admin", "/admin/dicts", "book", 11),
    ("admin_oplogs", "操作日志", "admin", "/admin/oplogs", "log", 12),
]

PERMISSIONS = [
    ("trip:read", "查看行程", "trip", "GET", "/api/v1/trips/{trip_id}"),
    ("trip:write", "编辑行程", "trip", "PATCH", "/api/v1/trips/{trip_id}/items/{item_id}"),
    ("conversation:read", "查看会话", "conversation", "GET", "/api/v1/conversations"),
    ("conversation:write", "发送消息", "conversation", "POST", "/api/v1/conversations/{id}/messages"),
    ("resource:read", "查询资源", "resource", "GET", "/api/v1/resources/pois"),
    ("export:create", "导出行程", "export", "POST", "/api/v1/trips/{trip_id}/exports"),
    ("system:log:read", "查看工具日志", "system", "GET", "/api/v1/tool-logs"),
    ("system:trip:read", "查看全部行程", "system", "GET", "/api/v1/admin/trips"),
    ("system:conversation:read", "查看全部会话", "system", "GET", "/api/v1/admin/conversations"),
    ("system:export:read", "查看导出记录", "system", "GET", "/api/v1/admin/exports"),
    ("rbac:role:list", "角色列表", "rbac", "GET", "/api/v1/admin/roles"),
    ("rbac:role:create", "新增角色", "rbac", "POST", "/api/v1/admin/roles"),
    ("rbac:role:update", "修改角色", "rbac", "PATCH", "/api/v1/admin/roles/{id}"),
    ("rbac:role:delete", "删除角色", "rbac", "DELETE", "/api/v1/admin/roles/{id}"),
    ("rbac:role:grant", "角色授权", "rbac", "PUT", "/api/v1/admin/roles/{id}/menus"),
    ("rbac:menu:list", "菜单列表", "rbac", "GET", "/api/v1/admin/menus"),
    ("rbac:menu:create", "新增菜单", "rbac", "POST", "/api/v1/admin/menus"),
    ("rbac:menu:update", "修改菜单", "rbac", "PATCH", "/api/v1/admin/menus/{id}"),
    ("rbac:menu:delete", "删除菜单", "rbac", "DELETE", "/api/v1/admin/menus/{id}"),
    ("rbac:permission:list", "权限列表", "rbac", "GET", "/api/v1/admin/permissions"),
    ("rbac:permission:create", "新增权限", "rbac", "POST", "/api/v1/admin/permissions"),
    ("rbac:permission:update", "修改权限", "rbac", "PATCH", "/api/v1/admin/permissions/{id}"),
    ("rbac:permission:delete", "删除权限", "rbac", "DELETE", "/api/v1/admin/permissions/{id}"),
    ("rbac:user:list", "用户列表", "rbac", "GET", "/api/v1/admin/users"),
    ("rbac:user:grant", "用户授权", "rbac", "PUT", "/api/v1/admin/users/{id}/roles"),
    ("ops:route:read", "查看线路库", "ops", "GET", "/api/v1/ops/routes"),
    ("ops:route:write", "维护线路库", "ops", "POST", "/api/v1/ops/routes"),
    ("ops:persona:read", "查看话术风格", "ops", "GET", "/api/v1/ops/personas"),
    ("ops:persona:write", "维护话术风格", "ops", "POST", "/api/v1/ops/personas"),
    ("system:dict:read", "查看字典", "system", "GET", "/api/v1/admin/styles"),
    ("system:dict:write", "维护字典", "system", "POST", "/api/v1/admin/styles"),
    ("system:oplog:read", "查看操作日志", "system", "GET", "/api/v1/admin/operations"),
    ("file:read", "查看与下载文件", "file", "GET", "/api/v1/files/{file_id}"),
    ("file:write", "上传文件", "file", "POST", "/api/v1/files"),
]

USER_PERMISSIONS = [
    "trip:read",
    "trip:write",
    "conversation:read",
    "conversation:write",
    "resource:read",
    "export:create",
    "file:read",
    "file:write",
]

ROLE_MENUS = {
    "ADMIN": [code for code, *_ in MENUS],
    "OPERATOR": [
        "chat", "trips", "tips", "admin",
        "admin_trips", "admin_conversations", "admin_exports",
        "admin_logs", "admin_routes", "admin_dicts", "admin_oplogs",
    ],
    "USER": ["chat", "trips", "tips"],
}

ROLE_PERMISSIONS = {
    "ADMIN": [code for code, *_ in PERMISSIONS],
    "OPERATOR": USER_PERMISSIONS + [
        "system:log:read",
        "system:trip:read",
        "system:conversation:read",
        "system:export:read",
        "ops:route:read",
        "system:dict:read",
        "system:oplog:read",
    ],
    "USER": USER_PERMISSIONS,
}


def _get_or_create_role(db: Session, code: str, name: str, description: str,
                        is_super: int = 0, login_scope: str = "ANY",
                        builtin_flag: int = 0) -> Role:
    """按编码取角色，缺失则创建；内置角色每次启动同步 is_super/登录侧别等属性。"""
    role = db.scalar(select(Role).where(Role.role_code == code))
    if role:
        if role.deleted:
            role.deleted = 0
        # 只同步内置角色的能力标记，不覆盖运营在后台改过的名称与描述
        if builtin_flag:
            role.is_super = is_super
            role.login_scope = login_scope
            role.builtin_flag = 1
        return role
    role = Role(
        role_code=code,
        role_name=name,
        description=description,
        status=1,
        is_super=is_super,
        login_scope=login_scope,
        builtin_flag=builtin_flag,
    )
    db.add(role)
    db.flush()  # 立刻取到自增 id，供后续关联表使用
    return role


def _get_or_create_menu(db: Session, code: str, name: str, parent_id: int | None,
                        path: str | None, icon: str | None, sort_no: int) -> Menu:
    """按编码取菜单，缺失则创建；已存在只复活软删，不覆盖路径与排序。"""
    menu = db.scalar(select(Menu).where(Menu.menu_code == code))
    if menu:
        if menu.deleted:
            menu.deleted = 0
        return menu
    menu = Menu(menu_code=code, menu_name=name, parent_id=parent_id, path=path,
                icon=icon, sort_no=sort_no, status=1)
    db.add(menu)
    db.flush()
    return menu


def _get_or_create_permission(db: Session, code: str, name: str, resource: str,
                              method: str, api_path: str) -> Permission:
    """按编码取接口权限，缺失则创建；已存在只复活软删，不覆盖方法/路径。"""
    permission = db.scalar(select(Permission).where(Permission.perm_code == code))
    if permission:
        if permission.deleted:
            permission.deleted = 0
        return permission
    permission = Permission(perm_code=code, perm_name=name, resource=resource,
                            method=method, api_path=api_path, status=1)
    db.add(permission)
    db.flush()
    return permission


def _link_role_menu(db: Session, role_id: int, menu_id: int) -> None:
    """建立角色-菜单关联；已存在则跳过，配合唯一约束避免重复插入。"""
    exists = db.scalar(
        select(RoleMenu).where(RoleMenu.role_id == role_id, RoleMenu.menu_id == menu_id)
    )
    if not exists:
        db.add(RoleMenu(role_id=role_id, menu_id=menu_id))


def _link_role_permission(db: Session, role_id: int, permission_id: int) -> None:
    """建立角色-权限关联；已存在则跳过。"""
    exists = db.scalar(
        select(RolePermission).where(
            RolePermission.role_id == role_id, RolePermission.permission_id == permission_id
        )
    )
    if not exists:
        db.add(RolePermission(role_id=role_id, permission_id=permission_id))


def _link_user_role(db: Session, user_id: int, role_id: int) -> None:
    """建立用户-角色关联；已存在则跳过。"""
    exists = db.scalar(
        select(UserRole).where(UserRole.user_id == user_id, UserRole.role_id == role_id)
    )
    if not exists:
        db.add(UserRole(user_id=user_id, role_id=role_id))


def _ensure_account(db: Session, username: str, password: str, nickname: str,
                    role_code: str, role_id: int) -> User:
    """确保账号存在：新建时写初始密码，已存在则保留原密码，只补角色关联。"""
    user = db.scalar(select(User).where(User.username == username))
    if not user:
        user = User(
            open_id=f"acct:{username}",
            username=username,
            password_hash=hash_password(password),
            nickname=nickname,
            email=None,
            source="WEB",
            role=role_code,
            status=1,
        )
        db.add(user)
        db.flush()
    elif not user.password_hash:
        # 仅当账号从未设置密码时才补默认口令，避免覆盖用户改过的密码
        user.password_hash = hash_password(password)
    _link_user_role(db, user.id, role_id)
    return user


def _seed_tags(db: Session) -> int:
    """补齐标签字典，返回本次新增数量；已有标签保持原描述与排序。"""
    existing = {code for code in db.scalars(select(TagDict.tag_code))}
    created = 0
    for code, name, category, desc, sort_no in TAGS:
        if code in existing:
            continue
        db.add(
            TagDict(
                tag_code=code,
                tag_name=name,
                category=category,
                description=desc,
                sort_no=sort_no,
                status=1,
            )
        )
        created += 1
    return created


def _seed_ops(db: Session) -> int:
    """补齐线路库与话术风格示例配置，返回新增条数；已存在的编码不覆盖。"""
    created = 0
    route = db.scalar(select(RouteTemplate).where(RouteTemplate.route_code == "DL-LJ-5D"))
    if not route:
        db.add(RouteTemplate(
            route_code="DL-LJ-5D",
            title="大理丽江经典 5 日",
            city="大理",
            day_count=5,
            tags="云南,古城,洱海,雪山",
            summary="大理古城 + 洱海环线 + 丽江古城 + 玉龙雪山，适合首次到访云南。",
            content=(
                "Day1 大理古城；Day2 洱海生态廊道与喜洲古镇；"
                "Day3 动车前往丽江；Day4 玉龙雪山一日；Day5 丽江古城返程。"
            ),
            status=1,
            sort_no=10,
        ))
        created += 1
    persona = db.scalar(select(AgentPersona).where(AgentPersona.persona_code == "CONSULTANT"))
    if not persona:
        db.add(AgentPersona(
            persona_code="CONSULTANT",
            persona_name="专业顾问",
            tone="专业",
            greeting="你好，我是你的旅行规划顾问，说说想去哪里、玩几天吧。",
            system_prompt="你是专业旅行顾问，回答简洁、给具体建议，不编造价格与班次。",
            status=1,
            sort_no=10,
        ))
        created += 1
    return created


def _encrypt_legacy_contacts(db: Session) -> int:
    """把历史明文邮箱/手机号加密并补盲索引，返回处理条数。

    早期版本直接存明文，这里做一次性迁移：已经是 enc:v1: 开头的跳过，
    因此每次启动执行也只是空跑一次查询，不会重复加密。
    """
    rows = db.scalars(
        select(User).where(
            User.deleted == 0,
            or_(
                and_(User.email.is_not(None), User.email.not_like("enc:v1:%")),
                and_(User.phone.is_not(None), User.phone.not_like("enc:v1:%")),
            ),
        )
    ).all()
    for user in rows:
        if user.email and not user.email.startswith("enc:v1:"):
            user.email_hash = blind_index(user.email, "email")
            user.email = encrypt(user.email)
        if user.phone and not user.phone.startswith("enc:v1:"):
            user.phone_hash = blind_index(user.phone, "phone")
            user.phone = encrypt(user.phone)
    return len(rows)


def seed_rbac() -> dict:
    """执行全部种子逻辑并返回统计；settings.seed_rbac 关闭时直接跳过。"""
    if not settings.seed_rbac:
        return {"skipped": True}
    with SessionLocal() as db:
        roles = {
            code: _get_or_create_role(db, code, name, desc, is_super, scope, builtin)
            for code, name, desc, is_super, scope, builtin in ROLES
        }
        menus = {}
        # 菜单按列表顺序创建，父节点先于子节点，因此可直接用 parent_code 取 id
        for code, name, parent_code, path, icon, sort_no in MENUS:
            parent_id = menus[parent_code].id if parent_code else None
            menus[code] = _get_or_create_menu(db, code, name, parent_id, path, icon, sort_no)
        permissions = {
            code: _get_or_create_permission(db, code, name, resource, method, api_path)
            for code, name, resource, method, api_path in PERMISSIONS
        }

        for role_code, menu_codes in ROLE_MENUS.items():
            for menu_code in menu_codes:
                _link_role_menu(db, roles[role_code].id, menus[menu_code].id)
        for role_code, perm_codes in ROLE_PERMISSIONS.items():
            for perm_code in perm_codes:
                _link_role_permission(db, roles[role_code].id, permissions[perm_code].id)

        _ensure_account(
            db,
            settings.seed_admin_username,
            settings.seed_admin_password,
            "系统管理员",
            "ADMIN",
            roles["ADMIN"].id,
        )
        _ensure_account(
            db,
            settings.seed_demo_username,
            settings.seed_demo_password,
            "演示旅行者",
            "USER",
            roles["USER"].id,
        )
        tags = _seed_tags(db)
        ops = _seed_ops(db)
        contacts = _encrypt_legacy_contacts(db)
        db.commit()  # 整体一次提交，任一环节异常则全部回滚

    summary = {
        "roles": len(roles),
        "menus": len(menus),
        "permissions": len(permissions),
        "tags": tags,
        "ops": ops,
        "contacts_encrypted": contacts,
        "admin": settings.seed_admin_username,
        "demo": settings.seed_demo_username,
    }
    log.info("rbac_seeded %s", summary)
    return summary
