"""后台 RBAC 管理请求模型。

编码类字段用正则约束大小写风格：角色编码全大写、菜单编码全小写、权限码小写带冒号，
保证前端与种子数据能按固定规则拼装；批量 id 列表限制最大长度，防止一次提交过大。
"""
from typing import Literal

from pydantic import BaseModel, Field, field_validator

# 状态只有启用/禁用两种，用 Literal 直接挡住 0/1 之外的值
Status = Literal[0, 1]


# 登录侧别：B 仅管理后台、C 仅 C 端、ANY 两端；由角色数据决定，不再按编码判断
LoginScope = Literal["B", "C", "ANY"]


class RoleCreateIn(BaseModel):
    role_code: str = Field(min_length=2, max_length=32, pattern=r"^[A-Z][A-Z0-9_]{1,31}$")
    role_name: str = Field(min_length=1, max_length=64)
    description: str | None = Field(default=None, max_length=255)
    status: Status = 1
    is_super: Status = 0
    login_scope: LoginScope = "ANY"


class RoleUpdateIn(BaseModel):
    # 角色编码创建后不可改，更新模型里刻意不提供 role_code
    role_name: str | None = Field(default=None, min_length=1, max_length=64)
    description: str | None = Field(default=None, max_length=255)
    status: Status | None = None
    is_super: Status | None = None
    login_scope: LoginScope | None = None


class MenuCreateIn(BaseModel):
    menu_code: str = Field(min_length=2, max_length=64, pattern=r"^[a-z][a-z0-9_]{1,63}$")
    menu_name: str = Field(min_length=1, max_length=64)
    parent_id: int | None = Field(default=None, ge=1)
    path: str | None = Field(default=None, max_length=128)
    icon: str | None = Field(default=None, max_length=64)
    sort_no: int = Field(default=0, ge=0, le=9999)
    status: Status = 1


class MenuUpdateIn(BaseModel):
    # 同样不允许改 menu_code，只开放展示与层级相关字段
    menu_name: str | None = Field(default=None, min_length=1, max_length=64)
    parent_id: int | None = Field(default=None, ge=1)
    path: str | None = Field(default=None, max_length=128)
    icon: str | None = Field(default=None, max_length=64)
    sort_no: int | None = Field(default=None, ge=0, le=9999)
    status: Status | None = None


class PermissionCreateIn(BaseModel):
    perm_code: str = Field(
        min_length=2, max_length=64, pattern=r"^[a-z][a-z0-9:_-]{1,63}$"
    )
    perm_name: str = Field(min_length=1, max_length=64)
    resource: str | None = Field(default=None, max_length=64)
    method: str | None = Field(default=None, max_length=16, pattern=r"^[A-Z]{3,8}$")
    api_path: str | None = Field(default=None, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    status: Status = 1

    @field_validator("method")
    @classmethod
    def upper_method(cls, value: str | None) -> str | None:
        # HTTP 方法统一转大写，避免 get/GET 被当成两条权限
        return value.upper() if value else value


class PermissionUpdateIn(BaseModel):
    perm_name: str | None = Field(default=None, min_length=1, max_length=64)
    resource: str | None = Field(default=None, max_length=64)
    method: str | None = Field(default=None, max_length=16, pattern=r"^[A-Z]{3,8}$")
    api_path: str | None = Field(default=None, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    status: Status | None = None

    @field_validator("method")
    @classmethod
    def upper_method(cls, value: str | None) -> str | None:
        return value.upper() if value else value


class MenuIdsIn(BaseModel):
    # 空列表表示清空授权，因此不能把 default_factory 去掉；上限防止超大批量写入
    menu_ids: list[int] = Field(default_factory=list, max_length=500)


class PermissionIdsIn(BaseModel):
    permission_ids: list[int] = Field(default_factory=list, max_length=500)


class RoleIdsIn(BaseModel):
    # 用户角色数量通常很少，上限比菜单/权限更小
    role_ids: list[int] = Field(default_factory=list, max_length=100)
