"""用户域模型：账号、会话、消息与需求槽位。

会话与消息是「多轮规划」的载体：Conversation 记录当前指向的行程，
Message 用会话内递增的 seq 保证顺序，RequirementSlot 保存抽取出的结构化需求。
"""
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import AuditMixin, Base, PKMixin


class User(Base, PKMixin, AuditMixin):
    """用户账号；open_id 与 username 都唯一，username 可为空以支持第三方登录。"""
    __tablename__ = "t_user"

    open_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    username: Mapped[str | None] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str | None] = mapped_column(String(255))  # pbkdf2 串，第三方账号为空
    # 邮箱与手机号落库前做 AES-GCM 加密，列宽容纳 nonce 与密文的 Base64；
    # *_hash 是 HMAC 盲索引，用于唯一性判断与按邮箱找回密码，不能反推明文
    email: Mapped[str | None] = mapped_column(String(512))
    email_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    nickname: Mapped[str | None] = mapped_column(String(64))
    avatar_url: Mapped[str | None] = mapped_column(String(255))
    phone: Mapped[str | None] = mapped_column(String(255))
    phone_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    gender: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")
    source: Mapped[str | None] = mapped_column(String(32), default="APP", server_default="APP")
    # role 是兼容旧逻辑的单角色字段；多角色以 t_user_role 关联表为准
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="USER", server_default="USER")
    status: Mapped[int | None] = mapped_column(Integer, default=1, server_default="1")  # 1 正常，0 禁用
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime)


class Conversation(Base, PKMixin, AuditMixin):
    """规划会话；current_trip_id 指向本次对话产出的最新行程，便于续聊定位。"""
    __tablename__ = "t_conversation"

    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("t_user.id"), nullable=False)
    title: Mapped[str | None] = mapped_column(String(128))
    last_intent: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[int | None] = mapped_column(Integer, default=1, server_default="1")
    current_trip_id: Mapped[int | None] = mapped_column(BigInteger)
    # message_count 与 last_message_at 是冗余字段，避免列表页每次都去聚合消息表
    message_count: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime)


class Message(Base, PKMixin, AuditMixin):
    """会话消息；seq 在会话内唯一递增，作为稳定排序键（不依赖时间戳）。"""
    __tablename__ = "t_message"

    conversation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("t_conversation.id"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)  # USER / ASSISTANT / SYSTEM
    content: Mapped[str | None] = mapped_column(Text)
    content_type: Mapped[str | None] = mapped_column(String(16), default="TEXT", server_default="TEXT")
    intent: Mapped[str | None] = mapped_column(String(32))
    stream_flag: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")
    token_count: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")
    latency_ms: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")  # 模型耗时埋点


class RequirementSlot(Base, PKMixin, AuditMixin):
    """需求槽位：把自然语言抽取成结构化字段，未填齐时驱动追问。"""
    __tablename__ = "t_requirement_slot"

    conversation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("t_conversation.id"), nullable=False
    )
    trip_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("t_trip.id"))
    slot_key: Mapped[str] = mapped_column(String(32), nullable=False)
    slot_value: Mapped[str | None] = mapped_column(String(255))
    value_type: Mapped[str | None] = mapped_column(String(16), default="TEXT", server_default="TEXT")
    required_flag: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")
    filled_flag: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")
    ask_count: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")  # 追问次数，防死循环
    confidence: Mapped[float | None] = mapped_column(Numeric(5, 4))  # 0~1 抽取置信度
    slot_source: Mapped[str | None] = mapped_column(String(16), default="EXTRACT", server_default="EXTRACT")
