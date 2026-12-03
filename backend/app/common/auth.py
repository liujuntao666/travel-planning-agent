"""请求级身份解析：从 Bearer 令牌还原 User，并提供角色/归属校验依赖。

令牌只证明「签名有效」，是否仍登录以 Redis 会话为准，
所以这里必须同时校验两者，单看令牌无法实现主动下线。
"""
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
    user = db.scalar(select(User).where(User.id == int(payload.get("sub", 0)), User.deleted == 0))
    if not user:
        raise UnauthorizedError("用户不存在")
    if (user.status or 1) != 1:
        raise UnauthorizedError("账号已被禁用")
    return user


def require_roles(*roles: str):
    """RBAC：限定角色集合，ADMIN 默认拥有全部权限。"""

    def dependency(user: User = Depends(get_current_user)) -> User:
        """命中角色白名单或为 ADMIN 才放行，否则 403。"""
        if user.role not in roles and user.role != "ADMIN":
            raise ForbiddenError("当前角色无权访问该资源")
        return user

    return dependency


def ensure_owner(user: User, owner_id: int) -> None:
    """数据归属校验：ADMIN 放行，其余用户只能操作自己的资源。"""
    if user.role == "ADMIN":
        return
    if owner_id != user.id:
        raise ForbiddenError("无权访问他人的资源")


def get_owned_conversation(db: Session, conversation_id: int, user: User) -> Conversation:
    """按 ID 取未删除会话并校验归属；不存在与无权访问分别报错。"""
    conversation = db.scalar(
        select(Conversation).where(Conversation.id == conversation_id, Conversation.deleted == 0)
    )
    if not conversation:
        raise NotFoundError("会话不存在")
    ensure_owner(user, conversation.user_id)
    return conversation


def get_owned_trip(db: Session, trip_id: int, user: User) -> Trip:
    """按 ID 取未删除行程并校验归属；不存在与无权访问分别报错。"""
    trip = db.scalar(select(Trip).where(Trip.id == trip_id, Trip.deleted == 0))
    if not trip:
        raise NotFoundError("行程不存在")
    ensure_owner(user, trip.user_id)
    return trip
