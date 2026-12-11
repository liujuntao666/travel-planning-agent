"""运营配置请求模型：线路库与话术风格的新增/修改。"""
from pydantic import BaseModel, Field

CodePattern = r"^[A-Za-z][A-Za-z0-9_-]{1,63}$"


class RouteTemplateCreateIn(BaseModel):
    route_code: str = Field(min_length=2, max_length=64, pattern=CodePattern)
    title: str = Field(min_length=1, max_length=128)
    city: str | None = Field(default=None, max_length=64)
    day_count: int = Field(default=3, ge=1, le=30)
    tags: str | None = Field(default=None, max_length=255)
    summary: str | None = Field(default=None, max_length=512)
    content: str | None = None
    status: int = Field(default=1, ge=0, le=1)
    sort_no: int = Field(default=0, ge=0, le=9999)


class RouteTemplateUpdateIn(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=128)
    city: str | None = Field(default=None, max_length=64)
    day_count: int | None = Field(default=None, ge=1, le=30)
    tags: str | None = Field(default=None, max_length=255)
    summary: str | None = Field(default=None, max_length=512)
    content: str | None = None
    status: int | None = Field(default=None, ge=0, le=1)
    sort_no: int | None = Field(default=None, ge=0, le=9999)


class AgentPersonaCreateIn(BaseModel):
    persona_code: str = Field(min_length=2, max_length=32, pattern=CodePattern)
    persona_name: str = Field(min_length=1, max_length=64)
    tone: str | None = Field(default=None, max_length=32)
    greeting: str | None = Field(default=None, max_length=255)
    system_prompt: str | None = None
    status: int = Field(default=1, ge=0, le=1)
    sort_no: int = Field(default=0, ge=0, le=9999)


class AgentPersonaUpdateIn(BaseModel):
    persona_name: str | None = Field(default=None, min_length=1, max_length=64)
    tone: str | None = Field(default=None, max_length=32)
    greeting: str | None = Field(default=None, max_length=255)
    system_prompt: str | None = None
    status: int | None = Field(default=None, ge=0, le=1)
    sort_no: int | None = Field(default=None, ge=0, le=9999)
