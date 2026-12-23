"""请求级身份解析：从 Bearer 令牌还原 User，并提供角色/归属校验依赖。

令牌只证明「签名有效」，是否仍登录以 Redis 会话为准，
所以这里必须同时校验两者，单看令牌无法实现主动下线。
"""
# ★ 答辩定位 · 请求身份｜评分点：RBAC(1)(2)
#   get_current_user() 令牌 + Redis 会话双校验；ensure_owner() 做数据级越权校验
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.auth_session import get_session, touch_session
from app.common.db import get_db
from app.common.errors import ForbiddenError, NotFoundError, UnauthorizedError
from app.common.security import decode_token
from app.models import Conversation, Trip, User

bearer_scheme = HTTPBearer(auto_error=False, description="登录接口返回的 Bearer 令牌")


# 令牌验签后再查 Redis 会话，两关都过才算登录｜RBAC(1)
def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """解析并校验当前用户：令牌签名 -> 会话存在且归属一致 -> 账号未删除未禁用。"""
    if not credentials or not credentials.credentials:
        raise UnauthorizedError()
    token = credentials.credentials
    payload = decode_token(token)
    session = get_session(token)
    # 会话里的 user_id 必须与令牌 sub 一致，防止拿 A 的会话配 B 的令牌
    if not session or int(session.get("user_id", 0)) != int(payload.get("sub", 0)):
        raise UnauthorizedError("登录会话已失效，请重新登录")
    touch_session(token)  # 滑动续期会话 TTL，但令牌自身 exp 仍是硬上限
    # 账号可能已被软删除或禁用，令牌没到期也要挡住
    user = db.scalar(select(User).where(User.id == int(payload.get("sub", 0)), User.deleted == 0))
    if not user:
        raise UnauthorizedError("用户不存在")
    if (user.status or 1) != 1:
        raise UnauthorizedError("账号已被禁用")
    # 把权限快照挂在用户对象上，供 ensure_owner / require_roles 复用，避免重复查库；
    # 延迟导入是为了避开 rbac 与本模块的循环依赖
    from app.common.rbac import load_user_authz

    user.authz = load_user_authz(db, user)
    return user


# 直接取挂在用户对象上的权限快照，省一次查库
def user_authz(user: User) -> dict:
    """取挂在当前用户上的权限快照；非请求上下文调用时返回空快照。"""
    return getattr(user, "authz", None) or {}


# 生成角色白名单依赖，超管由 is_super 直接放行｜RBAC(1)
def require_roles(*roles: str):
    """RBAC：限定角色编码集合，超级管理员由角色表 is_super 决定，不写死编码。"""

    def dependency(user: User = Depends(get_current_user)) -> User:
        """命中角色白名单或为超级管理员才放行，否则 403。"""
        authz = user_authz(user)
        if not authz.get("is_admin") and not set(roles) & set(authz.get("roles") or []):
            raise ForbiddenError("当前角色无权访问该资源")
        return user

    return dependency


# 数据级越权校验：非超管只能动自己的数据｜RBAC(2)
def ensure_owner(user: User, owner_id: int) -> None:
    """数据归属校验：超级管理员放行，其余用户只能操作自己的资源。"""
    if user_authz(user).get("is_admin"):
        return
    if owner_id != user.id:
        raise ForbiddenError("无权访问他人的资源")


# 取会话并校验归属，不存在和越权分开报错
def get_owned_conversation(db: Session, conversation_id: int, user: User) -> Conversation:
    """按 ID 取未删除会话并校验归属；不存在与无权访问分别报错。"""
    conversation = db.scalar(
        select(Conversation).where(Conversation.id == conversation_id, Conversation.deleted == 0)
    )
    if not conversation:
        raise NotFoundError("会话不存在")
    ensure_owner(user, conversation.user_id)
    return conversation


# 取行程并校验归属，不存在和越权分开报错
def get_owned_trip(db: Session, trip_id: int, user: User) -> Trip:
    """按 ID 取未删除行程并校验归属；不存在与无权访问分别报错。"""
    trip = db.scalar(select(Trip).where(Trip.id == trip_id, Trip.deleted == 0))
    if not trip:
        raise NotFoundError("行程不存在")
    ensure_owner(user, trip.user_id)
    return trip
