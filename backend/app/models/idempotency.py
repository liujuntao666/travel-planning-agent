"""幂等记录表：以 Idempotency-Key 作主键，保存请求指纹与首次成功响应。

不继承 PKMixin，主键直接用客户端传入的 request_id（限长 64）；
记录带 expires_at，过期后允许同 key 复用，避免表无限增长。
"""
from datetime import datetime

from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import AuditMixin, Base


class IdempotencyRecord(Base, AuditMixin):
    """唯一请求标识记录：同一 Idempotency-Key 只执行一次并回放响应。"""

    __tablename__ = "t_idempotency_record"

    request_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int | None] = mapped_column(Integer)
    method: Mapped[str] = mapped_column(String(8), nullable=False)
    path: Mapped[str] = mapped_column(String(255), nullable=False)
    # 请求体 SHA-256，用来识别「同 key 不同内容」的误用，比存原文省空间也更安全
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # 状态机：PROCESSING 处理中，DONE 已完成可回放；失败会被删除而非置为其它状态
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="PROCESSING", server_default="PROCESSING"
    )
    status_code: Mapped[int | None] = mapped_column(Integer)
    response_body: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)
