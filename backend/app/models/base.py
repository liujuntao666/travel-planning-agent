"""ORM 基类与公共字段：主键、审计时间、软删标记。

所有业务表都继承 PKMixin + AuditMixin，约定：
  id 自增主键；created_at/updated_at 由 ORM 维护；
  deleted 为软删标记（0 正常，1 已删），查询默认需要显式过滤 deleted == 0。
"""
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Integer, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# SQLite 不支持 BIGINT 自增主键，测试环境退化为 INTEGER
PK_TYPE = BigInteger().with_variant(Integer, "sqlite")


class Base(DeclarativeBase):
    """声明式基类，所有模型共享同一份 metadata 供建表使用。"""
    pass


class PKMixin:
    """自增主键混入；关联表也用它，便于统一按 id 操作。"""
    id: Mapped[int] = mapped_column(PK_TYPE, primary_key=True, autoincrement=True)


class AuditMixin:
    """审计字段混入：创建/更新时间与软删标记。

    created_at 只在插入时赋值；updated_at 在每次 update 时刷新；
    deleted 不做物理删除，保留历史记录便于追溯，查询时需自行加过滤条件。
    """
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), default=datetime.now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        server_default=func.now(),
        default=datetime.now,
        onupdate=datetime.now,
    )
    deleted: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
