"""用户画像模型：行为事件、标签字典、用户标签。

标签是规则引擎个性化推荐的输入；UserTag 用 (user_id, tag_code) 唯一，
重复打标走更新而非新增，score/confidence 反映权重与可信度。
"""
from sqlalchemy import (
    BigInteger,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import AuditMixin, Base, PKMixin


class UserEvent(Base, PKMixin, AuditMixin):
    """用户行为事件：只记录动作与对象标识，不保存对话原文。"""

    __tablename__ = "t_user_event"
    # 按用户+时间检索画像素材，索引列顺序与常见查询条件一致
    __table_args__ = (Index("idx_user_event_user_time", "user_id", "created_at"),)

    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("t_user.id"), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_type: Mapped[str | None] = mapped_column(String(32))
    target_id: Mapped[int | None] = mapped_column(BigInteger)


class TagDict(Base, PKMixin, AuditMixin):
    """标签字典；tag_code 唯一，category 是标签维度（预算/风格/活跃度等）。"""
    __tablename__ = "t_tag_dict"

    tag_code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    tag_name: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    sort_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class UserTag(Base, PKMixin, AuditMixin):
    """用户标签：带来源与置信度，支持按用户整体清除。"""

    __tablename__ = "t_user_tag"
    # 同一用户同一标签只有一条，避免重复打标导致权重虚高
    __table_args__ = (
        UniqueConstraint("user_id", "tag_code", name="AK_t_user_tag_user_code"),
        Index("idx_user_tag_user", "user_id"),
    )

    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("t_user.id"), nullable=False)
    tag_code: Mapped[str] = mapped_column(String(64), nullable=False)
    score: Mapped[float] = mapped_column(Numeric(5, 2), nullable=False, default=0, server_default="0")
    confidence: Mapped[float] = mapped_column(
        Numeric(5, 4), nullable=False, default=1, server_default="1"
    )
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default="RULE", server_default="RULE"
    )
