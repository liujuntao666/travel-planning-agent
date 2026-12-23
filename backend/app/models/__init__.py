"""模型汇总入口：集中导入所有 ORM 类，确保它们注册到同一份 metadata。

Base.metadata.create_all 依赖模块被导入后才能发现表定义，
因此建表前必须先 import app.models；__all__ 同时作为对外公开的模型清单。
"""
from app.models.base import Base
from app.models.chat import ChatMessage, ChatThread
from app.models.file import StoredFile
from app.models.idempotency import IdempotencyRecord
from app.models.log import ContentAuditLog, OperationLog, ToolCallLog
from app.models.ops import AgentPersona, RouteTemplate
from app.models.profile import TagDict, UserEvent, UserTag
from app.models.rbac import (
    Menu,
    Permission,
    Role,
    RoleMenu,
    RolePermission,
    UserRole,
)
from app.models.resource import (
    Hotel,
    Poi,
    Restaurant,
    TransportOption,
    TravelTips,
    TripStyle,
    Weather,
)
from app.models.trip import (
    Trip,
    TripDay,
    TripExport,
    TripItem,
    TripLodging,
    TripTransport,
    TripVersion,
)
from app.models.user import Conversation, Message, RequirementSlot, User

__all__ = [
    "Base",
    "ChatThread",
    "ChatMessage",
    "IdempotencyRecord",
    "StoredFile",
    "Role",
    "Menu",
    "Permission",
    "RoleMenu",
    "RolePermission",
    "UserRole",
    "User",
    "Conversation",
    "Message",
    "RequirementSlot",
    "Trip",
    "TripVersion",
    "TripDay",
    "TripItem",
    "TripLodging",
    "TripTransport",
    "TripExport",
    "Poi",
    "Hotel",
    "TransportOption",
    "Weather",
    "Restaurant",
    "TravelTips",
    "TripStyle",
    "ToolCallLog",
    "OperationLog",
    "RouteTemplate",
    "AgentPersona",
    "ContentAuditLog",
    "UserEvent",
    "TagDict",
    "UserTag",
]
