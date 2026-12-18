"""业务请求模型：登录、会话、聊天、行程条目、导出。

时间统一用 HH:MM 或 HH:MM:SS 字符串，跨字段约束（结束晚于开始、ref_id/ref_name 二选一）
放在 model_validator 里，保证进入服务层的数据已经是自洽的。
"""
# ══════════════════════════════════════════════════════════════════
# 接口参数校验
# (1) Pydantic 字段校验：类型、长度、正则、枚举；
#     model_validator 做跨字段校验（时间范围、ref_id/ref_name 二选一）；
#     422 的英文报错由 main.py 的 handler 翻译成中文。
# ══════════════════════════════════════════════════════════════════
from datetime import date, time
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

TIME_PATTERN = r"^([01]\d|2[0-3]):[0-5]\d(:[0-5]\d)?$"
Period = Literal["MORNING", "AFTERNOON", "EVENING", "MEAL"]
ItemType = Literal["POI", "RESTAURANT", "HOTEL", "TRANSPORT", "FREE"]
ExportFormat = Literal["PDF", "LONG_IMAGE", "WECHAT_ARTICLE"]


def _parse_time(value: str) -> time:
    # 兼容 HH:MM 与 HH:MM:SS 两种写法，短格式补上秒再交给 fromisoformat
    return time.fromisoformat(value if len(value) == 8 else f"{value}:00")


def _check_time_range(start: str | None, end: str | None) -> None:
    # 跨字段校验，结束时间必须晚于开始时间
    # 两端都传时才比较，允许只传一端；跨天场景不在这一层处理
    if start and end and _parse_time(end) <= _parse_time(start):
        raise ValueError("end_time 必须晚于 start_time")


class LoginIn(BaseModel):
    open_id: str = Field(min_length=1, max_length=64)
    nickname: str | None = Field(default=None, max_length=64)
    source: str = Field(default="APP", max_length=32)

    @field_validator("open_id")
    @classmethod
    def strip_open_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("open_id 不能为空")
        return value


class ConversationIn(BaseModel):
    user_id: int = Field(gt=0)
    title: str | None = Field(default=None, max_length=128)


class ChatIn(BaseModel):
    # 内容上限 2000，与 WebSocket 的 MAX_CONTENT 保持一致
    content: str = Field(min_length=1, max_length=2000)
    start_date: date | None = None

    @field_validator("content")
    @classmethod
    def strip_content(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("content 不能为空")
        return value


class ItemUpdateIn(BaseModel):
    start_time: str | None = Field(default=None, pattern=TIME_PATTERN)
    end_time: str | None = Field(default=None, pattern=TIME_PATTERN)
    period: Period | None = None
    note: str | None = Field(default=None, max_length=512)

    @model_validator(mode="after")
    def check_range(self):
        # 跨字段校验必须在所有字段就绪后做，字段级 validator 拿不到 end_time
        _check_time_range(self.start_time, self.end_time)
        return self


class ItemAddIn(BaseModel):
    day_index: int = Field(ge=1)
    item_type: ItemType = "POI"
    ref_id: int | None = Field(default=None, ge=1)
    ref_name: str | None = Field(default=None, max_length=128)
    start_time: str | None = Field(default=None, pattern=TIME_PATTERN)
    end_time: str | None = Field(default=None, pattern=TIME_PATTERN)
    duration_min: int | None = Field(default=None, ge=1, le=1440)
    period: Period | None = None
    note: str | None = Field(default=None, max_length=512)

    @model_validator(mode="after")
    def check_payload(self):
        _check_time_range(self.start_time, self.end_time)
        # ref_id 和 ref_name 至少提供一个，保证条目能定位到资源
        # 条目必须能定位到资源：要么给 id（库内），要么给名称（自由输入）
        if self.ref_id is None and not (self.ref_name or "").strip():
            raise ValueError("ref_id 与 ref_name 至少提供一个")
        return self


class MoveIn(BaseModel):
    direction: Literal["up", "down"]


class HotelReplaceIn(BaseModel):
    hotel_id: int = Field(gt=0)


class ExportIn(BaseModel):
    format: ExportFormat


class TripUpdateIn(BaseModel):
    """行程属性更新：归档标记与生命周期状态解耦，避免恢复时丢失业务状态。"""
    archived: bool | None = None
