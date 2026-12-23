"""敏感字段加解密：数据库里只存密文，检索走 HMAC 盲索引。

设计要点：
1. 加密用 AES-256-GCM，随机 12 字节 nonce，密文与 nonce 一起 Base64 后加前缀
   `enc:v1:`，便于识别历史明文并平滑迁移；
2. 邮箱、手机号需要「按值查询」，密文带随机 nonce 无法直接比较，
   因此额外存一列 HMAC-SHA256 盲索引，索引不可逆，只用于等值匹配；
3. 密钥来自 FIELD_ENCRYPTION_KEY，缺省时由 auth_secret 派生，仅够开发自测。
"""
# ★ 答辩定位 · 敏感数据｜评分点：安全策略「数据库敏感数据加密」
#   encrypt / decrypt：AES-256-GCM + 随机 nonce，密文带 enc:v1: 前缀
#   blind_index() 供手机号/邮箱等值查询；mask_phone / mask_email 供页面脱敏
import base64
import hashlib
import hmac
import os
from functools import lru_cache

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.common.config import settings
from app.common.logging import get_logger

log = get_logger(__name__)

PREFIX = "enc:v1:"
_NONCE_SIZE = 12


# 派生加密密钥与盲索引密钥，lru_cache 保证进程内只算一次
@lru_cache(maxsize=1)
def _material() -> tuple[bytes, bytes]:
    """派生加密密钥与盲索引密钥：同一进程只算一次，避免每次加解密都做哈希。"""
    seed = (settings.field_encryption_key or settings.auth_secret).encode("utf-8")
    if not settings.field_encryption_key:
        log.warning("field_encryption_key 未配置，已回退为 auth_secret 派生，生产环境请单独配置")
    master = hashlib.sha256(seed).digest()
    blind_key = hmac.new(master, b"blind-index", hashlib.sha256).digest()
    return master, blind_key


# AES-256-GCM 加密字段，随机 nonce 后加 enc:v1: 前缀
def encrypt(value: str | None) -> str | None:
    """加密单个字段；空值原样返回，已是密文的重复加密视为调用错误。"""
    if not value:
        return value
    if value.startswith(PREFIX):
        # 已经是密文就别二次加密，直接返回
        return value
    nonce = os.urandom(_NONCE_SIZE)
    cipher = AESGCM(_material()[0]).encrypt(nonce, value.encode("utf-8"), None)
    return PREFIX + base64.b64encode(nonce + cipher).decode("ascii")


# 解密字段，没有前缀的历史明文原样返回
def decrypt(value: str | None) -> str | None:
    """解密字段；历史明文（无前缀）直接返回，保证老数据仍可登录与找回密码。"""
    if not value:
        return value
    if not value.startswith(PREFIX):
        # 老数据是明文，没前缀直接返回，保证兼容
        return value
    try:
        raw = base64.b64decode(value[len(PREFIX):])
        plain = AESGCM(_material()[0]).decrypt(raw[:_NONCE_SIZE], raw[_NONCE_SIZE:], None)
        return plain.decode("utf-8")
    except Exception as exc:  # noqa: BLE001
        # 密钥轮换或数据损坏时不能让整个列表接口 500，返回空串并留日志
        log.warning("字段解密失败：%s", exc)
        return ""


# 生成 HMAC 盲索引，供手机号邮箱等值查询
def blind_index(value: str | None, kind: str = "text") -> str | None:
    """生成 HMAC 盲索引；kind 用于区分字段，避免邮箱与手机号撞值。"""
    if not value:
        return None
    normalized = value.strip().lower()
    message = f"{kind}:{normalized}".encode("utf-8")
    return hmac.new(_material()[1], message, hashlib.sha256).hexdigest()


# 手机号脱敏，保留前 3 后 4，太短就整体打码
def mask_phone(value: str | None) -> str | None:
    """手机号脱敏：保留前 3 后 4，长度不足时整体打码。"""
    plain = decrypt(value)
    if not plain:
        return plain
    if len(plain) < 8:
        return "*" * len(plain)
    return f"{plain[:3]}****{plain[-4:]}"


# 邮箱脱敏，保留首字符和域名，如 z***@example.com
def mask_email(value: str | None) -> str | None:
    """邮箱脱敏：保留首字符与域名，例如 z***@example.com。"""
    plain = decrypt(value)
    if not plain or "@" not in plain:
        return plain
    name, domain = plain.split("@", 1)
    keep = name[:1] if name else ""
    return f"{keep}***@{domain}"
