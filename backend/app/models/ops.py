"""运营配置模型：线路库模板与智能体话术风格。

这两张表是运营在后台维护的配置，读多写少：
  RouteTemplate 供运营沉淀可复用的线路样例；
  AgentPersona 控制智能体回复的语气与提示词，运营可切换档位。
"""
from sqlalchemy import Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import AuditMixin, Base, PKMixin


class RouteTemplate(Base, PKMixin, AuditMixin):
    """线路库模板；route_code 唯一，content 存行程要点文本，供运营参考与复制。"""
    __tablename__ = "t_route_template"

    route_code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    city: Mapped[str | None] = mapped_column(String(64))
    day_count: Mapped[int | None] = mapped_column(Integer, default=3, server_default="3")
    tags: Mapped[str | None] = mapped_column(String(255))
    summary: Mapped[str | None] = mapped_column(String(512))
    content: Mapped[str | None] = mapped_column(Text)
    status: Mapped[int | None] = mapped_column(Integer, default=1, server_default="1")
    sort_no: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")


class AgentPersona(Base, PKMixin, AuditMixin):
    """智能体话术风格；persona_code 唯一，system_prompt 供后续接入模型提示词。"""
    __tablename__ = "t_agent_persona"

    persona_code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    persona_name: Mapped[str] = mapped_column(String(64), nullable=False)
    tone: Mapped[str | None] = mapped_column(String(32))
    greeting: Mapped[str | None] = mapped_column(String(255))
    system_prompt: Mapped[str | None] = mapped_column(Text)
    status: Mapped[int | None] = mapped_column(Integer, default=1, server_default="1")
    sort_no: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")
