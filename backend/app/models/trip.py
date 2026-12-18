"""行程域模型：行程、版本、按天/条目/住宿/交通的明细与导出记录。

版本链是核心不变量：每次调整生成新的 TripVersion 并指向 base_version_id，
Trip 上的 current_version_no 指向当前生效版本，历史版本保留以便回滚。
天/条目/住宿挂在版本下，交通挂在版本下，导出记录同时引用行程与版本。
"""
# ══════════════════════════════════════════════════════════════════
# 行程表设计与逻辑外键
# (11) 行程主链：Trip → TripVersion → TripDay → TripItem/TripLodging；
#      版本快照 content_json 与明细表是有意冗余；
#      TripItem.ref_id 是多态引用（POI/餐厅/酒店），所以不建物理外键，
#      由 itinerary/service.py 负责查库校验。
# ══════════════════════════════════════════════════════════════════
from datetime import date, datetime, time

from sqlalchemy import (
    JSON,
    BigInteger,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Time,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import AuditMixin, Base, PKMixin


class Trip(Base, PKMixin, AuditMixin):
    """行程主表；trip_no 对外唯一，current_version_no 指向最新有效版本。"""
    __tablename__ = "t_trip"

    trip_no: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("t_user.id"), nullable=False)
    conversation_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("t_conversation.id")
    )
    title: Mapped[str | None] = mapped_column(String(128))
    origin_city: Mapped[str | None] = mapped_column(String(64))
    dest_cities: Mapped[str | None] = mapped_column(String(255))  # 多城市以分隔符拼接存储
    day_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    night_count: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")
    people_count: Mapped[int | None] = mapped_column(Integer, default=2, server_default="2")
    budget_total: Mapped[float | None] = mapped_column(Numeric(12, 2))
    budget_level: Mapped[str | None] = mapped_column(String(16))
    # style_code 外键到风格字典，默认 COMMON，决定每日点位数与节奏
    style_code: Mapped[str] = mapped_column(
        String(32), ForeignKey("t_trip_style.style_code"), nullable=False,
        default="COMMON", server_default="COMMON",
    )
    transport_mode: Mapped[str | None] = mapped_column(String(32))
    taboos: Mapped[str | None] = mapped_column(String(255))
    current_version_no: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")
    status: Mapped[int | None] = mapped_column(Integer, default=1, server_default="1")
    degrade_flag: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")  # 1 表示有外部数据降级
    # 归档与生命周期状态解耦：归档不再覆盖 status，恢复后可保留原业务状态
    archived_flag: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime)
    # 公开分享令牌：为空表示未分享，生成后可通过 /public/trips/{token} 免登录只读查看
    share_token: Mapped[str | None] = mapped_column(String(32), unique=True)
    # 出行提醒投递时间：为空表示尚未提醒，避免定时任务重复发送
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime)


class TripVersion(Base, PKMixin, AuditMixin):
    """行程版本快照；version_no 在同一行程内由业务保证递增，content_json 存整棵行程树。"""
    __tablename__ = "t_trip_version"

    trip_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("t_trip.id"), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    change_type: Mapped[str] = mapped_column(String(32), nullable=False, default="INIT", server_default="INIT")
    change_summary: Mapped[str | None] = mapped_column(String(512))
    # 指向上一个版本，形成可追溯的版本链，便于差异对比与回滚
    # base_version_id 形成版本链，回滚/对比时能追溯来源
    base_version_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("t_trip_version.id")
    )
    # content_json 是整棵行程快照；与下面的明细表同时保存是有意冗余
    content_json: Mapped[dict | None] = mapped_column(JSON)
    total_cost: Mapped[float | None] = mapped_column(Numeric(12, 2))
    # 同一行程由业务保证至多一个 current_flag=1，编辑只允许当前生效版本
    current_flag: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")
    valid_flag: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")  # 0 表示已作废


class TripDay(Base, PKMixin, AuditMixin):
    """行程中的一天；day_index 从 1 开始，按版本内序号排序。"""
    __tablename__ = "t_trip_day"

    trip_version_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("t_trip_version.id"), nullable=False
    )
    day_index: Mapped[int] = mapped_column(Integer, nullable=False)
    day_date: Mapped[date | None] = mapped_column(Date)
    city: Mapped[str | None] = mapped_column(String(64))
    theme: Mapped[str | None] = mapped_column(String(128))
    pace: Mapped[str | None] = mapped_column(String(16))
    remark: Mapped[str | None] = mapped_column(String(512))


class TripItem(Base, PKMixin, AuditMixin):
    """单日活动条目；period（上午/下午/晚上）加 seq 决定当天顺序。"""
    __tablename__ = "t_trip_item"

    trip_day_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("t_trip_day.id"), nullable=False
    )
    period: Mapped[str] = mapped_column(String(16), nullable=False)
    item_type: Mapped[str] = mapped_column(String(16), nullable=False, default="POI", server_default="POI")
    # 逻辑外键（多态）；没有物理 FK，由 add_item / replace_hotel 等服务层代码校验存在性
    ref_id: Mapped[int | None] = mapped_column(BigInteger)  # 指向 POI/餐厅等资源，跨库不加外键
    ref_name: Mapped[str | None] = mapped_column(String(128))
    start_time: Mapped[time | None] = mapped_column(Time)
    end_time: Mapped[time | None] = mapped_column(Time)
    duration_min: Mapped[int | None] = mapped_column(Integer)
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    distance_km: Mapped[float | None] = mapped_column(Numeric(8, 2))
    travel_min: Mapped[int | None] = mapped_column(Integer)
    ticket_price: Mapped[float | None] = mapped_column(Numeric(10, 2))
    booking_required: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")
    booking_advance_days: Mapped[int | None] = mapped_column(Integer)
    degrade_flag: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")
    note: Mapped[str | None] = mapped_column(String(512))


class TripLodging(Base, PKMixin, AuditMixin):
    """住宿安排；挂在某一天上，check_in/check_out 与 nights 需保持一致。"""
    __tablename__ = "t_trip_lodging"

    trip_day_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("t_trip_day.id"), nullable=False
    )
    hotel_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("t_hotel.id"))
    hotel_name: Mapped[str | None] = mapped_column(String(128))
    room_type: Mapped[str | None] = mapped_column(String(64))
    check_in: Mapped[date | None] = mapped_column(Date)
    check_out: Mapped[date | None] = mapped_column(Date)
    nights: Mapped[int | None] = mapped_column(Integer, default=1, server_default="1")
    price_per_night: Mapped[float | None] = mapped_column(Numeric(10, 2))
    total_price: Mapped[float | None] = mapped_column(Numeric(10, 2))
    distance_to_scenic: Mapped[float | None] = mapped_column(Numeric(8, 2))
    score: Mapped[float | None] = mapped_column(Numeric(4, 2))
    degrade_flag: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")


class TripTransport(Base, PKMixin, AuditMixin):
    """城际交通段；leg_index 表示第几段，往返或多城时按段排序。"""
    __tablename__ = "t_trip_transport"

    trip_version_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("t_trip_version.id"), nullable=False
    )
    leg_index: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    transport_type: Mapped[str] = mapped_column(String(24), nullable=False)
    option_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("t_transport_option.id")
    )
    carrier: Mapped[str | None] = mapped_column(String(64))
    trip_no: Mapped[str | None] = mapped_column(String(32))
    from_city: Mapped[str | None] = mapped_column(String(64))
    to_city: Mapped[str | None] = mapped_column(String(64))
    dep_station: Mapped[str | None] = mapped_column(String(128))
    arr_station: Mapped[str | None] = mapped_column(String(128))
    dep_time: Mapped[datetime | None] = mapped_column(DateTime)
    arr_time: Mapped[datetime | None] = mapped_column(DateTime)
    duration_min: Mapped[int | None] = mapped_column(Integer)
    price: Mapped[float | None] = mapped_column(Numeric(10, 2))
    transfer_desc: Mapped[str | None] = mapped_column(String(255))
    degrade_flag: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")


class TripExport(Base, PKMixin, AuditMixin):
    """导出行程记录；export_no 唯一，file_url 指向静态目录下的产物。"""
    __tablename__ = "t_trip_export"

    export_no: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    trip_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("t_trip.id"), nullable=False)
    # 必须记录版本，导出的是某一版快照而非「当前最新」，避免历史文件含义漂移
    trip_version_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("t_trip_version.id"), nullable=False
    )
    format: Mapped[str] = mapped_column(String(16), nullable=False)
    file_url: Mapped[str | None] = mapped_column(String(512))
    file_size: Mapped[int | None] = mapped_column(BigInteger)
    page_count: Mapped[int | None] = mapped_column(Integer)
    degrade_notice_count: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")
    status: Mapped[int | None] = mapped_column(Integer, default=1, server_default="1")
    fail_reason: Mapped[str | None] = mapped_column(String(255))
    # 文件过期清理标记：由 scheduler 清理过期导出文件后置 1，列表接口默认过滤
    expired_flag: Mapped[int | None] = mapped_column(Integer, default=0, server_default="0")
