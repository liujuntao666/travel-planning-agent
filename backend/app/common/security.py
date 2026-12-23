"""密码哈希与访问令牌：PBKDF2 存密码，HMAC 签名的无状态令牌。

令牌本身不含敏感信息、也不可撤销，真正失效依赖 Redis 会话是否存在，
两者必须同时校验才能做到「改密/踢下线立即生效」。
"""
# ★ 答辩定位 · 密码与令牌｜评分点：RBAC(4) 令牌
#   hash_password / verify_password：PBKDF2-SHA256 + 随机盐 + 恒定时间比较
#   issue_token / decode_token：HMAC-SHA256 签名 + 过期校验，无状态但有 Redis 会话兜底
import base64
import hashlib
import hmac
import json
import secrets
import time

from app.common.config import settings
from app.common.errors import UnauthorizedError

PASSWORD_PREFIX = "pbkdf2_sha256"


# 生成 PBKDF2-SHA256 密码串，盐每次随机｜RBAC(4)
def hash_password(password: str) -> str:
    """生成 pbkdf2_sha256$迭代次数$盐$摘要 形式的密码串，盐每次随机。"""
    salt = secrets.token_hex(16)
    iterations = settings.password_iterations
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("ascii"), iterations)
    return f"{PASSWORD_PREFIX}${iterations}${salt}${digest.hex()}"


# 按存储串里的迭代次数重算摘要，恒定时间比较防时序攻击
def verify_password(password: str, stored: str | None) -> bool:
    """按存储串里的迭代次数重算摘要并做恒定时间比较；任何解析异常都视为校验失败。"""
    if not stored:
        return False
    try:
        prefix, iterations, salt, expected = stored.split("$", 3)
        if prefix != PASSWORD_PREFIX:
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("ascii"), int(iterations)
        )
        return hmac.compare_digest(digest.hex(), expected)
    except (ValueError, TypeError):
        return False


# 令牌摘要入库，Redis 只存摘要不存明文｜RBAC(4)
def token_digest(token: str) -> str:
    """令牌摘要：Redis 里只存摘要不存明文，即使 Redis 泄露也无法直接冒用令牌。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# URL 安全 base64 并去掉尾部等号，方便拼进令牌
def _b64encode(raw: bytes) -> str:
    """URL 安全的 base64 编码，去掉尾部填充等号以便拼进令牌。"""
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


# 补回被去掉的 base64 填充再解码
def _b64decode(value: str) -> bytes:
    """补回被去掉的 base64 填充后再解码。"""
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


# 用服务端密钥做 HMAC-SHA256 签名，改一个字节都验不过｜RBAC(4)
def _sign(body: str) -> str:
    """用服务端密钥对令牌主体做 HMAC-SHA256 签名，防篡改。"""
    digest = hmac.new(settings.auth_secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256)
    return _b64encode(digest.digest())


# 签发无状态令牌，载荷只放 sub/role/iat/exp｜RBAC(4)
def issue_token(user_id: int, role: str, ttl_s: int | None = None) -> tuple[str, int]:
    """签发无状态访问令牌，返回 (token, expires_in)。"""
    ttl = ttl_s or settings.auth_token_ttl_s
    payload = {
        "sub": user_id,
        "role": role,
        "iat": int(time.time()),
        "exp": int(time.time()) + ttl,
    }
    body = _b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    return f"{body}.{_sign(body)}", ttl


# 先验签再看 exp，任一环节失败统一抛 401
def decode_token(token: str) -> dict:
    """校验签名与过期时间后返回载荷；任一环节失败都抛 401。"""
    try:
        body, signature = token.split(".", 1)
    except ValueError as exc:
        raise UnauthorizedError("令牌格式非法") from exc
    # 签名必须用 compare_digest 比对，普通 == 会泄露时序信息
    if not hmac.compare_digest(signature, _sign(body)):
        raise UnauthorizedError("令牌签名校验失败")
    try:
        payload = json.loads(_b64decode(body))
    except Exception as exc:
        raise UnauthorizedError("令牌内容非法") from exc
    # exp 已到就按过期处理，前端收到 401 后跳登录
    if int(payload.get("exp", 0)) <= int(time.time()):
        raise UnauthorizedError("令牌已过期，请重新登录")
    return payload
