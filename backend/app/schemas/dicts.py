"""字典维护请求模型：行程风格字典与标签字典。"""
from pydantic import BaseModel, Field

CodePattern = r"^[A-Za-z][A-Za-z0-9_-]{1,63}$"


class StyleCreateIn(BaseModel):
    style_code: str = Field(min_length=2, max_length=32, pattern=CodePattern)
    style_name: str = Field(min_length=1, max_length=32)
    min_poi_per_day: int = Field(default=1, ge=0, le=10)
    max_poi_per_day: int = Field(default=2, ge=1, le=10)
    pace: str | None = Field(default=None, max_length=16)
    poi_weight: str | None = Field(default=None, max_length=255)
    drive_limit_km: float | None = Field(default=None, ge=0, le=2000)
    nap_required: int = Field(default=0, ge=0, le=1)
    description: str | None = Field(default=None, max_length=255)
    status: int = Field(default=1, ge=0, le=1)


class StyleUpdateIn(BaseModel):
    style_name: str | None = Field(default=None, min_length=1, max_length=32)
    min_poi_per_day: int | None = Field(default=None, ge=0, le=10)
    max_poi_per_day: int | None = Field(default=None, ge=1, le=10)
    pace: str | None = Field(default=None, max_length=16)
    poi_weight: str | None = Field(default=None, max_length=255)
    drive_limit_km: float | None = Field(default=None, ge=0, le=2000)
    nap_required: int | None = Field(default=None, ge=0, le=1)
    description: str | None = Field(default=None, max_length=255)
    status: int | None = Field(default=None, ge=0, le=1)


class TagCreateIn(BaseModel):
    tag_code: str = Field(min_length=2, max_length=64, pattern=CodePattern)
    tag_name: str = Field(min_length=1, max_length=64)
    category: str = Field(min_length=1, max_length=32)
    description: str | None = Field(default=None, max_length=255)
    status: int = Field(default=1, ge=0, le=1)
    sort_no: int = Field(default=0, ge=0, le=9999)


class TagUpdateIn(BaseModel):
    tag_name: str | None = Field(default=None, min_length=1, max_length=64)
    category: str | None = Field(default=None, min_length=1, max_length=32)
    description: str | None = Field(default=None, max_length=255)
    status: int | None = Field(default=None, ge=0, le=1)
    sort_no: int | None = Field(default=None, ge=0, le=9999)
