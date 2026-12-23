"""用户接口：OpenID 免密登录、用户详情、创建会话。

这是演示用的轻量登录通道，与 /auth 的密码登录并存；除登录外都要求 Bearer 令牌，
并通过 ensure_owner 保证普通用户只能读取自己的数据。
"""
from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent_core.dialog import get_or_create_user
from app.common.auth import ensure_owner, get_current_user
from app.common.auth_session import create_session
from app.common.config import settings
from app.common.db import get_db
from app.common.errors import ForbiddenError, NotFoundError, UnauthorizedError
from app.common.oplog import record_login
from app.common.ratelimit import enforce
from app.common.rbac import can_login_portal, is_admin_user, load_user_authz
from app.common.security import issue_token
from app.models import Conversation, User
from app.profile.service import record_event
from app.schemas.requests import ConversationIn, LoginIn

router = APIRouter(tags=["users"])


# 演示用 OpenID 免密登录：共享限流、查库建会话并记日志
@router.post("/users/login")
def login(payload: LoginIn, request: Request, db: Session = Depends(get_db)) -> dict:
    """演示用 OpenID 免密登录：保留多登录方式，同时接入 Redis 会话与限流。

    不校验密码，安全性完全依赖调用方对 open_id 的信任，仅适合演示/内网。
    """
    ip = request.client.host if request.client else "unknown"
    # 与密码登录共用同一套 IP 限流 key，防止两条通道互相绕过
    enforce(
        f"login:ip:{ip}",
        settings.login_rate_limit,
        settings.login_rate_window_s,
        "登录请求过于频繁，请稍后再试",
    )
    user = get_or_create_user(db, payload.open_id, payload.nickname, payload.source)
    # 首次出现的 open_id 在这里落库，后面建会话要用这个 id
    db.commit()
    if (user.status or 1) != 1:
        record_login(db, request, username=user.username, user=user,
                     result="FAILURE", reason="账号已被禁用", channel="c")
        raise UnauthorizedError("账号已被禁用")
    authz = load_user_authz(db, user)
    # 免密通道同样属于 C 端，角色未授权 C 端登录的不从这里取会话
    if not can_login_portal(authz, "c"):
        record_login(db, request, username=user.username, user=user,
                     result="FAILURE", reason="非 C 端账号", channel="c")
        raise ForbiddenError("管理员账号请通过管理后台登录")
    # 签发令牌后写 Redis 会话，和密码登录保持一致
    token, expires_in = issue_token(user.id, user.role)
    create_session(
        token,
        user.id,
        user.role,
        username=user.username,
        nickname=user.nickname,
        roles=authz.get("roles", []),
        permissions=authz.get("permissions", []),
        ip=ip,
    )
    record_login(db, request, username=user.username, user=user,
                 result="SUCCESS", reason="免密登录成功", channel="c")
    return {
        "id": user.id,
        "open_id": user.open_id,
        "username": user.username,
        "nickname": user.nickname,
        "avatar_url": user.avatar_url,
        "source": user.source,
        "role": user.role,
        "status": user.status,
        "roles": authz.get("roles", []),
        "permissions": authz.get("permissions", []),
        "menus": authz.get("menus", []),
        "is_admin": authz.get("is_admin", False),
        "access_token": token,
        "token_type": "Bearer",
        "expires_in": expires_in,
    }


@router.get("/users/{user_id}")
def user_detail(
    user_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """用户详情：普通用户只能看自己，管理员可看任意用户；附带最近 20 条会话。"""
    ensure_owner(current, user_id)
    user = db.scalar(select(User).where(User.id == user_id, User.deleted == 0))
    if not user:
        raise NotFoundError("用户不存在")
    conversations = db.scalars(
        select(Conversation).where(Conversation.user_id == user.id, Conversation.deleted == 0)
        .order_by(Conversation.id.desc()).limit(20)
    ).all()
    return {
        "id": user.id,
        "open_id": user.open_id,
        "nickname": user.nickname,
        "role": user.role,
        "conversations": [
            {"id": c.id, "title": c.title, "last_intent": c.last_intent,
             "current_trip_id": c.current_trip_id, "last_message_at": c.last_message_at}
            for c in conversations
        ],
    }


@router.post("/conversations")
def create_conversation(
    payload: ConversationIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """创建会话：普通用户只能为自己建，管理员可代任意用户建；成功后记行为事件。"""
    # 局部导入避免模块级循环依赖（dialog 又会引用本模块相关的模型/服务）
    from app.agent_core.dialog import create_conversation as _create

    if not is_admin_user(db, current) and payload.user_id != current.id:
        raise ForbiddenError("只能为本人创建会话")
    user = db.scalar(select(User).where(User.id == payload.user_id, User.deleted == 0))
    if not user:
        raise NotFoundError("用户不存在")
    conversation = _create(db, user, payload.title)
    record_event(db, current.id, "new_conversation", "conversation", conversation.id)
    db.commit()
    return {"id": conversation.id, "user_id": conversation.user_id, "title": conversation.title}
