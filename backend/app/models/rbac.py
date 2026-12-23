"""RBAC 模型：角色、菜单、接口权限及三张多对多关联表。

编码字段（role_code/menu_code/perm_code）是业务唯一键，授权判断都用它；
关联表均带联合唯一约束，重复授权会在数据库层被拒绝。
"""
from sqlalchemy import BigInteger, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import AuditMixin, Base, PKMixin


class Role(Base, PKMixin, AuditMixin):
    """角色；role_code 为业务唯一标识，权限判定改由下列属性驱动，不写死编码。

    is_super：超级管理员，直通全部菜单与接口权限；
    login_scope：登录侧别，B=仅管理后台、C=仅 C 端、ANY=两端；
    builtin_flag：系统内置角色，接口层禁止删除。
    """
    __tablename__ = "t_role"

    role_code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    role_name: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    is_super: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    login_scope: Mapped[str] = mapped_column(String(8), default="ANY", server_default="ANY")
    builtin_flag: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class Menu(Base, PKMixin, AuditMixin):
    """菜单节点；parent_id 自关联成树，未加外键以便种子脚本按编码顺序插入。"""
    __tablename__ = "t_menu"

    menu_code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    menu_name: Mapped[str] = mapped_column(String(64), nullable=False)
    parent_id: Mapped[int | None] = mapped_column(BigInteger)
    path: Mapped[str | None] = mapped_column(String(128))
    icon: Mapped[str | None] = mapped_column(String(64))
    sort_no: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    status: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class Permission(Base, PKMixin, AuditMixin):
    """接口权限；perm_code 供代码里 require_permission 引用，api_path 仅供展示。"""
    __tablename__ = "t_permission"

    perm_code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    perm_name: Mapped[str] = mapped_column(String(64), nullable=False)
    resource: Mapped[str | None] = mapped_column(String(64))
    method: Mapped[str | None] = mapped_column(String(16))
    api_path: Mapped[str | None] = mapped_column(String(128))
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class RoleMenu(Base, PKMixin):
    """角色-菜单关联；联合唯一约束保证同一对关系不会重复。"""
    __tablename__ = "t_role_menu"
    __table_args__ = (UniqueConstraint("role_id", "menu_id", name="AK_role_menu"),)

    role_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("t_role.id"), nullable=False)
    menu_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("t_menu.id"), nullable=False)


class RolePermission(Base, PKMixin):
    """角色-权限关联；联合唯一约束保证同一对关系不会重复。"""
    __tablename__ = "t_role_permission"
    __table_args__ = (UniqueConstraint("role_id", "permission_id", name="AK_role_permission"),)

    role_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("t_role.id"), nullable=False)
    permission_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("t_permission.id"), nullable=False
    )


class UserRole(Base, PKMixin):
    """用户-角色关联；一个用户可挂多个角色，权限取并集。"""
    __tablename__ = "t_user_role"
    __table_args__ = (UniqueConstraint("user_id", "role_id", name="AK_user_role"),)

    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("t_user.id"), nullable=False)
    role_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("t_role.id"), nullable=False)
