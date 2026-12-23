"""认证与账号相关的请求模型。

所有校验都放在 Pydantic 层完成，路由里只处理业务逻辑；
密码策略（字母+数字）在注册、重置、改密三处复用同一个校验函数，避免规则漂移。
"""
# ══════════════════════════════════════════════════════════════════
# 认证相关参数校验
# (1) 用户名/邮箱/手机号用正则与长度约束，密码策略在注册、重置、改密三处复用；
#     验证码字段把 captcha_id 与 captcha_code 分开，答案只存在 Redis，不落库。
# ══════════════════════════════════════════════════════════════════
import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

USERNAME_PATTERN = r"^[A-Za-z0-9_]{3,32}$"
EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


def _check_password(value: str) -> str:
    # 最小强度：必须同时含字母与数字；长度由各字段的 min_length 控制
    if not re.search(r"[A-Za-z]", value) or not re.search(r"\d", value):
        raise ValueError("密码必须同时包含字母与数字")
    return value


class CaptchaMixin(BaseModel):
    # 验证码 id 与答案分开传：id 定位 Redis 中的答案，答案只做比对不落库
    captcha_id: str = Field(min_length=8, max_length=64)
    captcha_code: str = Field(min_length=2, max_length=8)


class RegisterIn(CaptchaMixin):
    username: str = Field(min_length=3, max_length=32, pattern=USERNAME_PATTERN)
    password: str = Field(min_length=8, max_length=64)
    nickname: str | None = Field(default=None, max_length=64)
    email: str | None = Field(default=None, max_length=128, pattern=EMAIL_PATTERN)
    phone: str | None = Field(default=None, max_length=32, pattern=r"^\+?\d{6,20}$")
    # 注册只在 C 端开放；传 b 会被拒绝，避免普通用户账号从管理后台自助开通
    channel: Literal["c", "b"] | None = None

    @field_validator("password")
    @classmethod
    def password_policy(cls, value: str) -> str:
        return _check_password(value)

    @field_validator("username")
    @classmethod
    def lower_username(cls, value: str) -> str:
        # 仅去首尾空白，不做大小写折叠；用户名大小写敏感由业务层决定
        return value.strip()


class PasswordLoginIn(CaptchaMixin):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=64)
    # 登录侧别：c=C 端（仅普通用户），b=B 端管理后台（仅管理员/运营）；不传则不做侧别限制
    channel: Literal["c", "b"] | None = None

    @field_validator("username")
    @classmethod
    def strip_username(cls, value: str) -> str:
        return value.strip()


class ForgotPasswordIn(CaptchaMixin):
    account: str = Field(min_length=1, max_length=128, description="用户名或邮箱")

    @field_validator("account")
    @classmethod
    def strip_account(cls, value: str) -> str:
        return value.strip()


class ResetPasswordIn(BaseModel):
    # 验证码与账号一起提交：验证码只对发起找回的账号有效，避免拿到码也无法改他人密码
    account: str = Field(min_length=1, max_length=128, description="用户名或邮箱")
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$", description="6 位数字验证码")
    new_password: str = Field(min_length=8, max_length=64)

    @field_validator("account")
    @classmethod
    def strip_account(cls, value: str) -> str:
        return value.strip()

    @field_validator("new_password")
    @classmethod
    def password_policy(cls, value: str) -> str:
        return _check_password(value)


class ProfileUpdateIn(BaseModel):
    """个人资料修改：字段缺省表示不修改，传空字符串表示清空。"""

    nickname: str | None = Field(default=None, max_length=64)
    email: str | None = Field(default=None, max_length=128)
    phone: str | None = Field(default=None, max_length=32)

    @field_validator("nickname", "email", "phone")
    @classmethod
    def strip_value(cls, value: str | None) -> str | None:
        # 去空白后把空串统一归一成 None，配合 model_fields_set 区分「清空」与「未传」
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("email")
    @classmethod
    def check_email(cls, value: str | None) -> str | None:
        # 更新场景允许清空，所以只在有值时才校验格式
        if value and not re.fullmatch(EMAIL_PATTERN, value):
            raise ValueError("邮箱格式不正确，例如 name@example.com")
        return value

    @field_validator("phone")
    @classmethod
    def check_phone(cls, value: str | None) -> str | None:
        if value and not re.fullmatch(r"^\+?\d{6,20}$", value):
            raise ValueError("手机号格式不正确，需为 6-20 位数字")
        return value


class PasswordChangeIn(BaseModel):
    old_password: str = Field(min_length=1, max_length=64)
    new_password: str = Field(min_length=8, max_length=64)

    @field_validator("new_password")
    @classmethod
    def password_policy(cls, value: str) -> str:
        return _check_password(value)
