"""审计与工具日志：外部工具调用记录、内容审核记录。

日志表只追加不修改，用于排障与合规追溯；tool 日志按 call_id 唯一，
content 审核日志存内容摘要而非原文，避免敏感文本二次落库。
"""
from datetime import datetime

from sqlalchemy import JSON, BigInteger, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import AuditMixin, Base, PKMixin


class ToolCallLog(Base, PKMixin, AuditMixin):
    """外部工具调用流水；call_id 唯一，cost_ms/status/degrade_flag 用于观测降级率与耗时。"""
    __tablename__ = "t_tool_call_log"

    call_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    trace_id: Mapped[str | None] = mapped_column(String(64))
    conversation_id: Mapped[int | None] = mapped_column(BigInteger)
    trip_id: Mapped[int | None] = mapped_column(BigInteger)
    tool_type: Mapped[str] = mapped_column(String(24), nullable=False)
    request_params: Mapped[dict | None] = mapped_column(JSON)
    response_summary: Mapped[str | None] = mapped_column(String(512))
    result_count: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str | None] = mapped_column(String(16), default="SUCCESS", server_default="SUCCESS")
    degrade_flag: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")
    cost_ms: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_msg: Mapped[str | None] = mapped_column(String(512))
    called_at: Mapped[datetime | None] = mapped_column(DateTime)


class ContentAuditLog(Base, PKMixin, AuditMixin):
    """内容审核记录；只存摘要与结论，原文留在业务表，减少敏感信息扩散。"""
    __tablename__ = "t_content_audit_log"

    biz_type: Mapped[str] = mapped_column(String(32), nullable=False)
    biz_id: Mapped[int | None] = mapped_column(BigInteger)
    conversation_id: Mapped[int | None] = mapped_column(BigInteger)
    content_digest: Mapped[str | None] = mapped_column(String(64))
    audit_result: Mapped[str | None] = mapped_column(String(16), default="PASS", server_default="PASS")
    risk_level: Mapped[str | None] = mapped_column(String(16))
    risk_label: Mapped[str | None] = mapped_column(String(64))
    auditor: Mapped[str | None] = mapped_column(String(32), default="MACHINE", server_default="MACHINE")
    handle_action: Mapped[str | None] = mapped_column(String(64))
    audited_at: Mapped[datetime | None] = mapped_column(DateTime)


class OperationLog(Base, PKMixin, AuditMixin):
    """后台操作审计日志：谁在什么时间改了哪个对象，改前改后各是什么。

    只追加不修改；before_json/after_json 保存变更前后的字段快照，
    既用于追责，也能按快照把记录手工还原回去（对应答辩里的「能否用日志恢复数据」）。
    """
    __tablename__ = "t_operation_log"

    operator_id: Mapped[int | None] = mapped_column(BigInteger)
    operator_name: Mapped[str | None] = mapped_column(String(64))
    module: Mapped[str] = mapped_column(String(32), nullable=False)  # rbac / ops / dict / file
    action: Mapped[str] = mapped_column(String(32), nullable=False)  # CREATE / UPDATE / DELETE / GRANT
    target_type: Mapped[str | None] = mapped_column(String(32))
    target_id: Mapped[str | None] = mapped_column(String(64))
    summary: Mapped[str | None] = mapped_column(String(255))
    before_json: Mapped[str | None] = mapped_column(Text)
    after_json: Mapped[str | None] = mapped_column(Text)
    ip: Mapped[str | None] = mapped_column(String(64))
    trace_id: Mapped[str | None] = mapped_column(String(64))
    result: Mapped[str | None] = mapped_column(String(16), default="SUCCESS", server_default="SUCCESS")
