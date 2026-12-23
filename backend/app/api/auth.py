"""认证接口：验证码、注册、登录、登出、当前用户权限、忘记密码重置。

本模块只处理账号域能力，是唯一允许匿名访问（注册/登录/找回）的业务路由。
除验证码、注册、登录、找回与重置外，其余接口都要求 Bearer 令牌，依赖
get_current_user 做会话校验、load_user_authz 取权限快照；限流与失败锁定共用 Redis 计数。
"""
# ★ 答辩定位 · 认证接口｜评分点：RBAC(1) 登录返回权限、RBAC(4) 令牌
#   login() 六道检查 → _issue_login() 签发令牌并建 Redis 会话 → me() 返回权限快照
#   change_password() 改密后吊销其它会话；logout() 只吊销当前令牌
import hashlib
import hmac
import secrets
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.common.auth import bearer_scheme, get_current_user
from app.common.auth_session import (
    create_session,
    revoke_other_sessions,
    revoke_session,
    revoke_user_sessions,
    session_count,
)
from app.common.captcha import generate_captcha, verify_captcha
from app.common.config import settings
from app.common.crypto import blind_index, decrypt, encrypt
from app.common.db import get_db
from app.common.errors import ConflictError, ForbiddenError, UnauthorizedError, ValidationError
from app.common.logging import get_logger
from app.common.notify import send_reset_code
from app.common.oplog import record_login
from app.common.ratelimit import (
    clear_login_failures,
    enforce,
    login_locked,
    record_login_failure,
)
from app.common.rbac import can_login_portal, invalidate_user_authz, load_user_authz
from app.common.redis_client import (
    cache_delete,
    cache_get,
    cache_set,
    redis_backend,
)
from app.common.security import hash_password, issue_token, verify_password
from app.models import Role, User, UserRole
from app.schemas.auth import (
    ForgotPasswordIn,
    PasswordChangeIn,
    PasswordLoginIn,
    ProfileUpdateIn,
    RegisterIn,
    ResetPasswordIn,
)

router = APIRouter(prefix="/auth", tags=["auth"])

# 找回密码的验证码摘要按用户 ID 存放；尝试次数单独计数，成功或超限后一并删除
RESET_PREFIX = "pwd:reset:"
RESET_ATTEMPT_PREFIX = "pwd:reset:try:"
RESET_CODE_INVALID = "验证码无效或已过期"

log = get_logger(__name__)


# 验证码摘要用 HMAC，缓存泄露也还原不出原始 6 位码
def _code_digest(code: str) -> str:
    """验证码只有 6 位、可穷举，用带服务端密钥的 HMAC 存摘要，缓存泄露也无法离线还原。"""
    return hmac.new(
        settings.auth_secret.encode("utf-8"), code.encode("utf-8"), hashlib.sha256
    ).hexdigest()


# 取客户端 IP：优先 X-Forwarded-For，限流和失败锁定都按它算
def client_ip(request: Request) -> str:
    # 优先取 X-Forwarded-For 的第一个地址；该头只有在可信反向代理改写时才可靠，
    # 直接暴露到公网时客户端可伪造，限流与锁定会因此失效，部署时需注意
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",", 1)[0].strip()
    return request.client.host if request.client else "unknown"


# 用户对象转 dict：邮箱手机号都是密文，给前端前先解密
def _user_dict(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "open_id": user.open_id,
        "nickname": user.nickname,
        # 库里存的是密文，返回给本人前解密；管理端列表则走脱敏
        "email": decrypt(user.email),
        "phone": decrypt(user.phone),
        "avatar_url": user.avatar_url,
        "role": user.role,
        "status": user.status,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
    }


# 主角色只做展示兜底，真正鉴权还是走 load_user_authz
def _primary_role(authz: dict, user: User) -> str:
    # 令牌与会话里只存一个主角色，仅用于展示和兜底；真正的权限判定始终走 load_user_authz
    return authz.get("primary_role") or user.role


# 组装登录响应：把 roles/permissions/menus 一并给前端
def _login_payload(db: Session, user: User, token: str, expires_in: int, authz: dict) -> dict:
    return {
        "user": _user_dict(user),
        "access_token": token,
        "token_type": "Bearer",
        "expires_in": expires_in,
        "roles": authz.get("roles", []),
        "permissions": authz.get("permissions", []),
        "menus": authz.get("menus", []),
        "is_admin": authz.get("is_admin", False),
    }


# 登录侧别校验：C 端只放 C/ANY，B 端只放 B/ANY，查角色表配置
def _ensure_channel_allowed(authz: dict, channel: str | None) -> None:
    """按角色的 login_scope 校验登录侧别：C 端只放 C/ANY，B 端只放 B/ANY。

    侧别来自角色表配置而非固定编码，新增角色只需勾选登录侧别即可；
    不传 channel 的老客户端（脚本、单测）不做限制，保持兼容；
    校验放在密码与状态之后，避免变成账号角色探测入口。
    """
    if not channel:
        return
    if not can_login_portal(authz, channel):
        if channel == "c":
            raise ForbiddenError("管理员账号请通过管理后台登录")
        raise ForbiddenError("普通用户请通过 C 端登录")


# 签发 JWT 后再建 Redis 会话，两步都成才算登录完成
def _issue_login(db: Session, user: User, ip: str) -> dict:
    # 先按当前 RBAC 快照签发 JWT，再在 Redis 建会话；两步都完成才算登录成功
    authz = load_user_authz(db, user)
    token, expires_in = issue_token(user.id, _primary_role(authz, user))
    # create_session 同时写 token 摘要和 user->sessions 集合，后续单点/批量吊销都依赖这个集合
    create_session(
        token,
        user.id,
        _primary_role(authz, user),
        username=user.username,
        nickname=user.nickname,
        roles=authz.get("roles", []),
        permissions=authz.get("permissions", []),
        ip=ip,
    )
    return _login_payload(db, user, token, expires_in, authz)


# 验证码接口：答案只进 Redis，响应只给 captcha_id 和图片
@router.get("/captcha")
def captcha() -> dict:
    """生成图形验证码，返回 captcha_id 与图片；答案只存 Redis，不随响应下发。"""
    return generate_captcha()


# 注册接口：IP 限流 + 验证码 + 唯一校验，成功即登录
@router.post("/register")
def register(payload: RegisterIn, request: Request, db: Session = Depends(get_db)) -> dict:
    """注册并直接登录：IP 限流 + 验证码校验，用户名/open_id 唯一，注册成功即签发会话。"""
    ip = client_ip(request)
    # 管理后台不开放自助注册：新账号一律从 C 端注册，再由管理员在后台授权角色
    if payload.channel == "b":
        raise ForbiddenError("管理后台不开放自助注册，请在 C 端注册后由管理员授权")
    # 先限流再验验证码：避免被刷时白白消耗验证码生成与 Redis 查询
    enforce(
        f"register:ip:{ip}",
        settings.register_rate_limit,
        settings.register_rate_window_s,
        "注册请求过于频繁，请稍后再试",
    )
    if not verify_captcha(payload.captcha_id, payload.captcha_code):
        raise ValidationError("验证码错误或已失效")

    # 账号体系用 acct:<username> 合成 open_id，与第三方登录共用同一个唯一键
    exists = db.scalar(
        select(User).where(
            or_(User.username == payload.username, User.open_id == f"acct:{payload.username}")
        )
    )
    if exists:
        raise ConflictError("用户名已被占用")

    user = User(
        open_id=f"acct:{payload.username}",
        username=payload.username,
        password_hash=hash_password(payload.password),
        nickname=payload.nickname or payload.username,
        # 邮箱与手机号加密落库，另存盲索引供按值查询
        email=encrypt(payload.email),
        email_hash=blind_index(payload.email, "email"),
        phone=encrypt(payload.phone),
        phone_hash=blind_index(payload.phone, "phone"),
        source="WEB",
        role="USER",
        status=1,
    )
    db.add(user)
    db.flush()  # 先拿到自增 id，才能写 UserRole
    role = db.scalar(select(Role).where(Role.role_code == "USER", Role.deleted == 0))
    if role:
        # 角色表被清空时不阻塞注册，权限由 load_user_authz 回退到 user.role
        db.add(UserRole(user_id=user.id, role_id=role.id))
    # 用户和角色一次提交，避免留下半成品账号
    db.commit()
    return _issue_login(db, user, ip)  # 注册即登录，省去前端再跳一次登录


# 密码登录：六道检查顺序固定，先便宜后昂贵，最后才发令牌
@router.post("/login")
def login(payload: PasswordLoginIn, request: Request, db: Session = Depends(get_db)) -> dict:
    """密码登录：限流 → 锁定 → 验证码 → 密码 → 状态 → 侧别，检查顺序固定不可调换。"""
    ip = client_ip(request)
    # 顺序不能换：限流最便宜，锁定次之，验证码再挡住脚本，密码校验要查库+哈希最贵，状态放最后。
    # 若先校验密码再限流，暴力破解就能绕过限流并放大数据库压力；若先判状态，禁用账号会变成探测信号。
    # 1) 按 IP 限流，最早拦截高频请求
    enforce(
        f"login:ip:{ip}",
        settings.login_rate_limit,
        settings.login_rate_window_s,
        "登录请求过于频繁，请稍后再试",
    )
    # 2) 账号或 IP 失败次数达阈值则临时锁定，避免继续消耗昂贵的密码校验
    if login_locked(payload.username, ip):
        record_login(db, request, username=payload.username, user=None,
                     result="FAILURE", reason="账号临时锁定", channel=payload.channel)
        raise UnauthorizedError("登录失败次数过多，账号已临时锁定，请稍后再试")
    # 3) 验证码在查库前校验，防止脚本直接压到数据库
    if not verify_captcha(payload.captcha_id, payload.captcha_code):
        record_login(db, request, username=payload.username, user=None,
                     result="FAILURE", reason="验证码错误", channel=payload.channel)
        raise ValidationError("验证码错误或已失效")

    # 4) 账号不存在与密码错误合并成同一句提示，避免账号枚举
    user = db.scalar(
        select(User).where(User.username == payload.username, User.deleted == 0)
    )
    if not user or not verify_password(payload.password, user.password_hash):
        # 账号不存在时 user 为 None，靠 operator_name 记下被尝试的用户名
        record_login(db, request, username=payload.username, user=user,
                     result="FAILURE", reason="账号或密码错误", channel=payload.channel)
        record_login_failure(payload.username, ip)  # 只在失败时计数
        raise UnauthorizedError("账号或密码错误")
    # 5) 密码正确后再判状态，禁用账号同样返回 401 但不计入失败次数
    if (user.status or 1) != 1:
        record_login(db, request, username=payload.username, user=user,
                     result="FAILURE", reason="账号已被禁用", channel=payload.channel)
        raise UnauthorizedError("账号已被禁用，请联系管理员")

    # 6) 侧别校验：C 端不接受管理后台账号，B 端不接受普通用户，避免两套前端互相串用
    try:
        _ensure_channel_allowed(load_user_authz(db, user), payload.channel)
    except ForbiddenError as exc:
        # 侧别不匹配也是一次登录尝试，记下原因后原样抛出
        record_login(db, request, username=payload.username, user=user,
                     result="FAILURE", reason=str(exc), channel=payload.channel)
        raise

    # 登录成功必须清零失败计数，否则窗口内继续累计会误触发锁定
    clear_login_failures(payload.username, ip)
    user.last_login_at = datetime.now()
    db.commit()
    issued = _issue_login(db, user, ip)
    # 会话签发成功后才记成功，避免 Redis 异常时留下一条假的「登录成功」
    record_login(db, request, username=user.username, user=user,
                 result="SUCCESS", reason="登录成功", channel=payload.channel)
    return issued


# 登出接口：只吊销当前令牌对应会话，其他设备不受影响
@router.post("/logout")
def logout(
    current: User = Depends(get_current_user),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> dict:
    """登出：只吊销当前令牌对应的会话，其他设备不受影响；无令牌也返回成功以保持幂等。"""
    # 没带令牌就跳过吊销，仍返回成功以保证幂等
    if credentials:
        revoke_session(credentials.credentials, current.id)
    return {"message": "已安全退出登录"}


# 当前用户接口：返回 RBAC 快照和在线会话数，权限读缓存
@router.get("/me")
def me(current: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    """返回当前用户、RBAC 快照与在线会话数；权限读 Redis 缓存，不每次全量查库。"""
    authz = load_user_authz(db, current)
    return {
        "user": _user_dict(current),
        "roles": authz.get("roles", []),
        "permissions": authz.get("permissions", []),
        "menus": authz.get("menus", []),
        "is_admin": authz.get("is_admin", False),
        "session": {
            "count": session_count(current.id),
            "backend": redis_backend(),
        },
    }


# 改资料接口：只改请求体里出现过的字段，没传就保持原值
@router.patch("/profile")
def update_profile(
    payload: ProfileUpdateIn,
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """更新个人资料：只处理请求体里显式出现的字段，字段缺省即保持不变。"""
    # model_fields_set 用来区分「没传」与「传了空串」，空串用于清空字段
    provided = payload.model_fields_set

    if "nickname" in provided:
        if not payload.nickname:
            raise ValidationError("昵称不能为空")
        current.nickname = payload.nickname

    if "email" in provided:
        # 邮箱允许清空；非空时用盲索引查重，密文带随机 nonce 不能直接比较
        if payload.email:
            duplicated = db.scalar(
                select(User).where(
                    User.email_hash == blind_index(payload.email, "email"),
                    User.id != current.id,
                    User.deleted == 0,
                )
            )
            if duplicated:
                raise ConflictError("该邮箱已被其他账号使用")
        current.email = encrypt(payload.email) if payload.email else None
        current.email_hash = blind_index(payload.email, "email")

    if "phone" in provided:
        current.phone = encrypt(payload.phone) if payload.phone else None
        current.phone_hash = blind_index(payload.phone, "phone")

    # 提交后刷新，返回给前端的是最新解密资料
    db.commit()
    db.refresh(current)
    return {"message": "个人资料已更新", "user": _user_dict(current)}


# 改密接口：验原密码后更新，并踢掉除本机外的其他会话
@router.post("/password/change")
def change_password(
    payload: PasswordChangeIn,
    request: Request,
    current: User = Depends(get_current_user),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> dict:
    """修改密码：校验原密码后更新，并吊销除当前令牌外的其他会话。"""
    ip = client_ip(request)
    # 按用户维度限流，防止拿到令牌后反复爆破原密码
    enforce(f"pwd:change:{current.id}", 5, 300, "修改密码过于频繁，请稍后再试")

    # 第三方免密账号可能没有 password_hash，这里一并视为原密码错误
    if not current.password_hash or not verify_password(payload.old_password, current.password_hash):
        raise ValidationError("原密码不正确")
    if payload.old_password == payload.new_password:
        raise ValidationError("新密码不能与原密码相同")

    current.password_hash = hash_password(payload.new_password)
    # 改密先落库再吊销会话，顺序别反
    db.commit()

    revoked = 0
    # 保留当前设备的令牌，其余会话全部失效；这样改密后本端无需重新登录
    if credentials and credentials.credentials:
        revoked = revoke_other_sessions(current.id, credentials.credentials)
    clear_login_failures(current.username or "", ip)  # 顺带解除该账号的失败锁定

    message = "密码已更新，其他设备已退出登录" if revoked else "密码已更新"
    return {"message": message, "revoked_sessions": revoked}


# 找回密码接口：验证码 + 账号限频，验证码只存摘要、异步发信
@router.post("/password/forgot")
def forgot_password(
    payload: ForgotPasswordIn,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> dict:
    """发起找回：图形验证码通过后，向账号绑定的邮箱发送 6 位验证码。

    响应与账号是否存在无关，验证码本身也绝不出现在响应里，避免账号枚举与
    凭用户名直接重置他人密码；未配置 SMTP 时只写开发日志，生产需配置邮件。
    """
    ip = client_ip(request)
    enforce(f"forgot:ip:{ip}", 5, 300, "找回密码请求过于频繁，请稍后再试")
    if not verify_captcha(payload.captcha_id, payload.captcha_code):
        raise ValidationError("验证码错误或已失效")

    user = db.scalar(
        select(User).where(
            User.deleted == 0,
            or_(User.username == payload.account,
                User.email_hash == blind_index(payload.account, "email")),
        )
    )
    response = {
        "message": "如果账号存在且已绑定邮箱，验证码已发送；未收到请联系管理员",
        "expires_in": settings.password_reset_ttl_s,
    }
    # 账号查不到也返回同一响应，不给枚举信号
    if not user:
        return response

    # 同一账号限频，避免把找回接口当成给他人邮箱刷信的通道
    enforce(f"forgot:user:{user.id}", 3, 600, "该账号找回请求过于频繁，请稍后再试")

    code = f"{secrets.randbelow(1_000_000):06d}"
    code_key = f"{RESET_PREFIX}{user.id}"
    attempt_key = f"{RESET_ATTEMPT_PREFIX}{user.id}"
    cache_delete(code_key, attempt_key)
    # 只存摘要，缓存泄漏也无法还原验证码；有效期与提示文案保持一致
    cache_set(code_key, _code_digest(code), settings.password_reset_ttl_s)

    # 邮件放到响应后异步发，避免响应耗时差异被用来判断账号是否存在
    background_tasks.add_task(
        send_reset_code, decrypt(user.email), code, max(1, settings.password_reset_ttl_s // 60)
    )
    log.info("password_reset_code_issued user_id=%s", user.id)

    if settings.password_reset_debug:
        # 仅联调/自动化测试使用，生产必须保持关闭
        response["debug_code"] = code
    return response


# 重置密码接口：账号 + 一次性验证码，改密后清会话和权限缓存
@router.post("/password/reset")
def reset_password(
    payload: ResetPasswordIn, request: Request, db: Session = Depends(get_db)
) -> dict:
    """用账号 + 一次性验证码重置密码：校验通过后改密、吊销全部会话并清权限缓存。"""
    ip = client_ip(request)
    enforce(f"reset:ip:{ip}", 10, 300, "重置请求过于频繁，请稍后再试")

    user = db.scalar(
        select(User).where(
            User.deleted == 0,
            or_(User.username == payload.account,
                User.email_hash == blind_index(payload.account, "email")),
        )
    )
    # 账号不存在与验证码错误返回同一文案，避免被用来探测账号是否注册
    if not user:
        raise ValidationError(RESET_CODE_INVALID)

    code_key = f"{RESET_PREFIX}{user.id}"
    attempt_key = f"{RESET_ATTEMPT_PREFIX}{user.id}"
    expected = cache_get(code_key)
    if not expected:
        raise ValidationError(RESET_CODE_INVALID)

    attempts = int(cache_get(attempt_key) or 0)
    if attempts >= settings.password_reset_max_attempts:
        cache_delete(code_key, attempt_key)
        raise ValidationError("验证码错误次数过多，请重新获取")

    if not secrets.compare_digest(expected, _code_digest(payload.code)):
        # 输错计数达到上限即作废验证码，必须重新走找回流程
        cache_set(attempt_key, str(attempts + 1), settings.password_reset_ttl_s)
        raise ValidationError(RESET_CODE_INVALID)

    # 全部校验通过才动密码，失败分支一律不改库
    user.password_hash = hash_password(payload.new_password)
    db.commit()
    cache_delete(code_key, attempt_key)  # 一次性语义：用后即删，防重放
    revoke_user_sessions(user.id)  # 所有设备下线，强制用新密码重新登录
    invalidate_user_authz(user.id)  # 权限快照随会话一起重建，避免旧快照残留
    clear_login_failures(user.username or "", ip)
    return {"message": "密码已重置，请使用新密码登录"}
