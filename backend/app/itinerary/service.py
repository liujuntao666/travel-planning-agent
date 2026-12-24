# 行程持久化与版本管理：把引擎产出的 plan 落成 Trip/TripDay/TripItem 等结构化表，并维护版本快照。
# 输入是 plan 字典或编辑指令，输出序列化后的行程 JSON；是对话链路与手动编辑共用的写入入口。
# 关键不变量：任何一次变更都产生新版本且只有一个 current_flag=1，旧版本只读保留，回滚即切换 current_flag。
# ══════════════════════════════════════════════════════════════════
# 数据持久化：版本、事务与并发保护
# (11) 逻辑外键校验：add_item 查 Poi、replace_hotel 查 Hotel 与房量；
# (12) 事务边界：版本头 + 明细表 + current_flag 在同一事务；路由统一 commit。
#      编辑前先 _recalc_plan，有 ERROR 直接抛 409，不写新版本；
#      只能编辑 current_flag=1 的版本，防止拿着旧版本行 id 覆盖新版本。
# ══════════════════════════════════════════════════════════════════
import copy
import uuid
from datetime import date, datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.common.errors import ConflictError, NotFoundError, ValidationError
from app.itinerary.engine import PlanInput, _budget, build_plan
from app.itinerary.geo import from_minutes, to_minutes
from app.itinerary.styles import get_style
from app.itinerary.validator import validate_plan
from app.models import (
    Conversation,
    Hotel,
    Poi,
    Trip,
    TripDay,
    TripItem,
    TripLodging,
    TripTransport,
    TripVersion,
)
from app.tools.base import ToolBundle


def new_trip(db: Session, user_id: int, conversation_id: int | None, plan: dict) -> Trip:
    """只创建 Trip 主记录（不含版本），行程号按时间+随机后缀生成，避免并发重号。

    状态固定为 2（已生成），降级标记跟随 plan，供列表页直接筛选「信息待确认」的行程。
    """
    trip_info = plan["trip"]
    trip = Trip(
        trip_no=f"TRIP{datetime.now():%Y%m%d%H%M%S}{uuid.uuid4().hex[:4].upper()}",
        user_id=user_id,
        conversation_id=conversation_id,
        title=trip_info["title"],
        origin_city=trip_info["origin_city"],
        dest_cities=trip_info["dest_cities"],
        day_count=trip_info["day_count"],
        night_count=trip_info["night_count"],
        people_count=trip_info["people_count"],
        budget_total=trip_info.get("budget_total"),
        budget_level=trip_info.get("budget_level"),
        style_code=trip_info["style_code"],
        transport_mode=trip_info.get("transport_mode"),
        taboos=trip_info.get("taboos"),
        current_version_no=0,
        status=2,
        degrade_flag=1 if plan.get("degrade_flag") else 0,
    )
    db.add(trip)
    db.flush()
    return trip


def create_plan(db: Session, user_id: int, conversation_id: int | None, plan: dict) -> Trip:
    """新建行程并写入 v1 快照；「新建」与「改版」共用 save_version，避免两套落库逻辑分叉。"""
    trip = new_trip(db, user_id, conversation_id, plan)
    save_version(db, trip, plan, "INIT", "首次生成完整行程")
    return trip


def save_version(db: Session, trip: Trip, plan: dict, change_type: str, summary: str,
                 base_version_id: int | None = None) -> TripVersion:
    """把一份 plan 落成新版本快照：写版本头、明细行，并把 Trip 主记录同步到最新。

    版本号在事务内取 max+1，依赖单写者语义；快照内容以 content_json 为准，
    明细表（day/item/lodging/transport）是为了查询与编辑时能按行定位而做的冗余展开。
    base_version_id 记录「从哪一版改来」，用于版本对比与追溯。
    """
    # 版本号在事务内取 max+1，写入新版本快照后同步 current_flag 和 Trip 摘要
    version_no = (db.scalar(
        select(func.max(TripVersion.version_no)).where(TripVersion.trip_id == trip.id)
    ) or 0) + 1
    version = TripVersion(
        trip_id=trip.id,
        version_no=version_no,
        change_type=change_type,
        change_summary=summary[:500],
        base_version_id=base_version_id,
        content_json=plan,
        total_cost=(plan.get("budget") or {}).get("total"),
        current_flag=0,
        valid_flag=1 if plan.get("valid_flag") else 0,
    )
    db.add(version)
    db.flush()

    # 明细展开：逐日、逐条目、逐晚住宿写入，顺序与 plan 内顺序一致，便于前端按 id 直接编辑
    for day_data in plan.get("days", []):
        day = TripDay(
            trip_version_id=version.id,
            day_index=day_data["day_index"],
            day_date=date.fromisoformat(day_data["day_date"]) if day_data.get("day_date") else None,
            city=day_data.get("city"),
            theme=day_data.get("theme"),
            pace=day_data.get("pace"),
            remark=day_data.get("remark"),
        )
        db.add(day)
        db.flush()
        for item_data in day_data.get("items", []):
            db.add(TripItem(
                trip_day_id=day.id,
                period=item_data.get("period") or "MORNING",
                item_type=item_data.get("item_type") or "POI",
                ref_id=item_data.get("ref_id"),
                ref_name=item_data.get("ref_name"),
                start_time=_time(item_data.get("start_time")),
                end_time=_time(item_data.get("end_time")),
                duration_min=item_data.get("duration_min"),
                seq=item_data.get("seq") or 1,
                distance_km=item_data.get("distance_km"),
                travel_min=item_data.get("travel_min"),
                ticket_price=item_data.get("ticket_price"),
                booking_required=item_data.get("booking_required") or 0,
                booking_advance_days=item_data.get("booking_advance_days"),
                degrade_flag=item_data.get("degrade_flag") or 0,
                note=item_data.get("note"),
            ))
        lodging_data = day_data.get("lodging")
        if lodging_data:
            db.add(TripLodging(
                trip_day_id=day.id,
                hotel_id=lodging_data.get("hotel_id"),
                hotel_name=lodging_data.get("hotel_name"),
                room_type=lodging_data.get("room_type"),
                check_in=_date(lodging_data.get("check_in")),
                check_out=_date(lodging_data.get("check_out")),
                nights=lodging_data.get("nights") or 1,
                price_per_night=lodging_data.get("price_per_night"),
                total_price=lodging_data.get("total_price"),
                distance_to_scenic=lodging_data.get("distance_to_scenic"),
                score=lodging_data.get("score"),
                degrade_flag=lodging_data.get("degrade_flag") or 0,
            ))

    for leg in plan.get("transports", []):
        db.add(TripTransport(
            trip_version_id=version.id,
            leg_index=leg.get("leg_index") or 1,
            transport_type=leg.get("transport_type") or "HIGHSPEED",
            option_id=leg.get("option_id"),
            carrier=leg.get("carrier"),
            trip_no=leg.get("trip_no"),
            from_city=leg.get("from_city"),
            to_city=leg.get("to_city"),
            dep_station=leg.get("dep_station"),
            arr_station=leg.get("arr_station"),
            dep_time=_datetime(leg.get("dep_time")),
            arr_time=_datetime(leg.get("arr_time")),
            duration_min=leg.get("duration_min"),
            price=leg.get("price"),
            transfer_desc=leg.get("transfer_desc"),
            degrade_flag=leg.get("degrade_flag") or 0,
        ))

    # 唯一生效版本：先把同行程其他版本置 0，再把新版本置 1，保证任一时刻至多一个 current
    db.execute(
        update(TripVersion).where(TripVersion.trip_id == trip.id, TripVersion.id != version.id)
        .values(current_flag=0)
    )
    version.current_flag = 1
    # Trip 主记录同步为最新版本摘要，列表页无需联查版本表即可展示
    trip_info = plan["trip"]
    trip.title = trip_info.get("title") or trip.title
    trip.day_count = trip_info["day_count"]
    trip.night_count = trip_info["night_count"]
    trip.people_count = trip_info["people_count"]
    trip.budget_total = trip_info.get("budget_total")
    trip.budget_level = trip_info.get("budget_level")
    trip.style_code = trip_info["style_code"]
    trip.transport_mode = trip_info.get("transport_mode")
    trip.taboos = trip_info.get("taboos")
    trip.current_version_no = version_no
    trip.status = 2
    trip.degrade_flag = 1 if plan.get("degrade_flag") else 0
    db.flush()
    return version


def current_version(db: Session, trip: Trip) -> TripVersion:
    """取当前生效版本；理论上必然存在，取不到说明数据被破坏，直接抛 404 而不是静默兜底。"""
    version = db.scalar(
        select(TripVersion).where(
            TripVersion.trip_id == trip.id,
            TripVersion.current_flag == 1,
            TripVersion.deleted == 0,
        ).order_by(TripVersion.version_no.desc())
    )
    if not version:
        raise NotFoundError("行程版本不存在")
    return version


def get_version(db: Session, trip: Trip, version_id: int) -> TripVersion:
    """按 id 取指定版本，并校验归属：跨行程拿版本 id 视为不存在，防止越权读取。"""
    version = db.scalar(
        select(TripVersion).where(
            TripVersion.id == version_id,
            TripVersion.trip_id == trip.id,
            TripVersion.deleted == 0,
        )
    )
    if not version:
        raise NotFoundError("行程版本不存在")
    return version


def get_trip(db: Session, trip_id: int) -> Trip:
    """按 id 取未删除行程；不存在抛 404，作为所有行程接口的统一入口。"""
    trip = db.scalar(select(Trip).where(Trip.id == trip_id, Trip.deleted == 0))
    if not trip:
        raise NotFoundError("行程不存在")
    return trip


def serialize_trip(db: Session, trip: Trip, version: TripVersion | None = None) -> dict:
    """把版本快照与明细表合成前端所需的行程 JSON。

    以 content_json 为骨架（它才是排期真相），再把数据库行 id 按 (天序号, seq) 回填进去，
    使前端既能拿到完整内容，又能用行 id 发起增删改；找不到对应行时保留原 JSON 不报错。
    """
    version = version or current_version(db, trip)
    # 深拷贝：content_json 是 ORM 里的可变 dict，直接改会污染会话中的版本对象
    plan = copy.deepcopy(version.content_json or {})
    plan["id"] = trip.id
    plan["trip_no"] = trip.trip_no
    plan["status"] = trip.status
    plan["archived_flag"] = trip.archived_flag
    plan["archived_at"] = trip.archived_at.isoformat() if trip.archived_at else None
    plan["conversation_id"] = trip.conversation_id
    plan["version"] = {
        "id": version.id,
        "version_no": version.version_no,
        "change_type": version.change_type,
        "change_summary": version.change_summary,
        "total_cost": float(version.total_cost) if version.total_cost is not None else None,
        "current_flag": version.current_flag,
        "valid_flag": version.valid_flag,
        "created_at": version.created_at.isoformat() if version.created_at else None,
        "base_version_id": version.base_version_id,
    }

    days = db.scalars(
        select(TripDay).where(
            TripDay.trip_version_id == version.id, TripDay.deleted == 0
        ).order_by(TripDay.day_index)
    ).all()
    row_by_index = {d.day_index: d for d in days}
    for day in plan.get("days", []):
        row = row_by_index.get(day["day_index"])
        if not row:
            continue
        day["id"] = row.id
        items = db.scalars(
            select(TripItem).where(
                TripItem.trip_day_id == row.id, TripItem.deleted == 0
            ).order_by(TripItem.seq)
        ).all()
        # 以 seq 作为 JSON 与数据库行的对应键；重排后 seq 会被重编，故二者必须同源
        item_by_seq = {i.seq: i for i in items}
        for item in day.get("items", []):
            db_item = item_by_seq.get(item.get("seq"))
            if db_item:
                item["id"] = db_item.id
                item["trip_day_id"] = row.id
        lodging = db.scalar(
            select(TripLodging).where(
                TripLodging.trip_day_id == row.id, TripLodging.deleted == 0
            ).order_by(TripLodging.id.desc())
        )
        if lodging and day.get("lodging"):
            day["lodging"]["id"] = lodging.id

    transports = db.scalars(
        select(TripTransport).where(
            TripTransport.trip_version_id == version.id, TripTransport.deleted == 0
        ).order_by(TripTransport.leg_index)
    ).all()
    # 交通腿用 leg_index 对应，因为一趟行程每段的 leg_index 唯一
    db_legs = {t.leg_index: t for t in transports}
    for leg in plan.get("transports", []):
        row = db_legs.get(leg.get("leg_index"))
        if row:
            leg["id"] = row.id
    return plan


def list_versions(db: Session, trip: Trip) -> list[dict]:
    """列出版本摘要（不含 content_json），按版本号倒序，供前端版本列表展示。"""
    rows = db.scalars(
        select(TripVersion).where(
            TripVersion.trip_id == trip.id, TripVersion.deleted == 0
        ).order_by(TripVersion.version_no.desc())
    ).all()
    return [
        {
            "id": v.id,
            "version_no": v.version_no,
            "change_type": v.change_type,
            "change_summary": v.change_summary,
            "total_cost": float(v.total_cost) if v.total_cost is not None else None,
            "current_flag": v.current_flag,
            "valid_flag": v.valid_flag,
            "created_at": v.created_at.isoformat() if v.created_at else None,
        }
        for v in rows
    ]


def activate_version(db: Session, trip: Trip, version_id: int) -> dict:
    """回滚/切换生效版本：只改 current_flag 与 trip.current_version_no，不复制数据、不新增版本。

    这是「指针切换」语义：历史版本本身不变，因此回滚后可再次切回，且版本号不回退。
    """
    version = get_version(db, trip, version_id)
    db.execute(
        update(TripVersion).where(TripVersion.trip_id == trip.id).values(current_flag=0)
    )
    version.current_flag = 1
    trip.current_version_no = version.version_no
    db.flush()
    return serialize_trip(db, trip, version)


def compare_versions(db: Session, trip: Trip, base_id: int, target_id: int) -> dict:
    """比较两版差异：以 (天序号, seq, 名称) 为条目身份做集合差，得出新增/删除与费用变化。

    只看名称与位置，不比较价格或时长，因此「同名条目改时间」不会体现在 added/removed 里。
    """
    base = get_version(db, trip, base_id)
    target = get_version(db, trip, target_id)
    base_plan = base.content_json or {}
    target_plan = target.content_json or {}
    base_names = {
        (d["day_index"], i.get("seq"), i.get("ref_name"))
        for d in base_plan.get("days", []) for i in d.get("items", [])
    }
    target_names = {
        (d["day_index"], i.get("seq"), i.get("ref_name"))
        for d in target_plan.get("days", []) for i in d.get("items", [])
    }
    added = [n[2] for n in target_names - base_names]
    removed = [n[2] for n in base_names - target_names]
    return {
        "base": {"id": base.id, "version_no": base.version_no, "total_cost": float(base.total_cost or 0)},
        "target": {"id": target.id, "version_no": target.version_no, "total_cost": float(target.total_cost or 0)},
        "added": added,
        "removed": removed,
        "cost_delta": float(target.total_cost or 0) - float(base.total_cost or 0),
        "summary": target.change_summary,
    }


def _time(value):
    """把「HH:MM[:SS]」字符串或 time 转成 time；已是 time 则原样返回，兼容手工构造与反序列化两条来源。"""
    if value is None:
        return None
    if hasattr(value, "hour"):
        return value
    from datetime import time as t
    parts = str(value).split(":")
    return t(int(parts[0]), int(parts[1]), int(float(parts[2])) if len(parts) > 2 else 0)


def _date(value):
    """把日期字符串或 date 转成 date；只取前 10 位，容忍带时间的 ISO 串。"""
    if value is None:
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _datetime(value):
    """把 ISO 字符串或 datetime 转成 datetime；已是 datetime 则原样返回。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


# ---------------------------------------------------------------- 手动编辑

def _locate_item(plan: dict, day_index: int, seq: int) -> dict:
    """在 plan 的 JSON 骨架里按 (天, seq) 定位条目；找不到抛 404，作为所有编辑操作的定位原语。"""
    for day in plan.get("days", []):
        if day["day_index"] == day_index:
            for item in day.get("items", []):
                if item.get("seq") == seq:
                    return item
    raise NotFoundError("行程条目不存在")


def _resolve_item_row(db: Session, trip: Trip, item_id: int) -> tuple[TripItem, TripDay]:
    """由条目 id 反查条目行与所属天，并强制校验「只能编辑当前生效版本」。

    这一步是并发保护：若用户拿着旧版本的行 id 来改，说明其视图已过期，直接 409 让其刷新。
    """
    # 并发控制——只允许编辑当前生效版本，旧版本行 id 直接 409
    item = db.scalar(select(TripItem).where(TripItem.id == item_id, TripItem.deleted == 0))
    if not item:
        raise NotFoundError("行程条目不存在")
    day = db.scalar(select(TripDay).where(TripDay.id == item.trip_day_id, TripDay.deleted == 0))
    if not day:
        raise NotFoundError("行程日不存在")
    version = db.scalar(select(TripVersion).where(TripVersion.id == day.trip_version_id))
    if not version or not version.current_flag:
        raise ConflictError("只能编辑当前生效版本")
    if version.trip_id != trip.id:
        raise NotFoundError("行程条目不存在")
    return item, day


def _renumber(day: dict) -> None:
    """按开始时间重排当天条目并重编 seq；无时间的条目排最后，保证重编后序号与时间轴一致。"""
    day["items"].sort(key=lambda i: (to_minutes(i.get("start_time"), 24 * 60), i.get("seq") or 0))
    for idx, item in enumerate(day["items"], 1):
        item["seq"] = idx


def _recalc_plan(db: Session, trip: Trip, plan: dict) -> None:
    """编辑后重算预算与校验结果；只依赖 plan 内已有数据，不重新调工具取数。

    因此手动改价、改时间不会刷新实时数据，这是有意的：编辑是用户对既有方案的微调。
    """
    style = get_style(db, trip.style_code)
    info = plan["trip"]
    input_ = PlanInput(
        origin=info["origin_city"],
        dest_cities=[c.strip() for c in info["dest_cities"].split("/") if c.strip()],
        day_count=info["day_count"],
        people=info["people_count"],
        budget_total=info.get("budget_total"),
        style_code=info["style_code"],
        transport_mode=info.get("transport_mode"),
        start_date=date.fromisoformat(info["start_date"]) if info.get("start_date") else None,
        title=info.get("title"),
    )
    plan["budget"] = _budget(plan["days"], plan["transports"], input_, info.get("budget_level") or "舒适")
    plan["issues"] = validate_plan(plan, style)
    plan["valid_flag"] = not any(i["level"] == "ERROR" for i in plan["issues"])


def _save_edit(db: Session, trip: Trip, plan: dict, change_type: str, summary: str) -> dict:
    """编辑的统一收口：先重算，若有 ERROR 直接拒绝，否则基于当前版本写新快照。

    拒绝而非自动修复，是因为时段冲突需要用户决定改哪个，系统不能替他做取舍。
    """
    # 先重算预算/校验，出现 ERROR 直接抛 409，禁止脏数据落库
    base = current_version(db, trip)
    _recalc_plan(db, trip, plan)
    if any(i["level"] == "ERROR" for i in plan["issues"]):
        raise ConflictError("存在时段冲突或排期错误，请先调整：" + plan["issues"][0]["message"])
    save_version(db, trip, plan, change_type, summary, base_version_id=base.id)
    return serialize_trip(db, trip)


def update_item(db: Session, trip: Trip, item_id: int, payload: dict) -> dict:
    """修改条目时段/备注；时间变了就重算时长，并重排当天序号。

    只接受 start_time/end_time/period/note 四个字段，名称与价格不在此接口开放。
    """
    item, day_row = _resolve_item_row(db, trip, item_id)
    plan = copy.deepcopy(current_version(db, trip).content_json)
    target = _locate_item(plan, day_row.day_index, item.seq)
    for key in ("start_time", "end_time", "period", "note"):
        if payload.get(key) is not None:
            target[key] = payload[key]
    if target.get("start_time") and target.get("end_time"):
        # 时长由起止时间推导，避免前端传了时间却忘了同步 duration_min
        target["duration_min"] = max(0, to_minutes(target["end_time"]) - to_minutes(target["start_time"]))
    day = next(d for d in plan["days"] if d["day_index"] == day_row.day_index)
    _renumber(day)
    return _save_edit(db, trip, plan, "MANUAL_EDIT", f"手动修改「{target.get('ref_name')}」时段")


def replace_item(db: Session, trip: Trip, item_id: int, to_name: str) -> dict:
    """把某个条目换成另一个景点：同城优先匹配景点库，命中则同步 ref_id 与门票价。

    库里找不到时只改显示名称并保留原票价——用户可能只是想换成「自由活动」这类
    非景点条目，直接拒绝会让这种最常见的诉求无法落地。
    """
    item, day_row = _resolve_item_row(db, trip, item_id)
    name = (to_name or "").strip()
    if not name:
        raise ValidationError("请提供要替换成的景点名称")
    plan = copy.deepcopy(current_version(db, trip).content_json)
    target = _locate_item(plan, day_row.day_index, item.seq)
    day_plan = next(d for d in plan["days"] if d["day_index"] == day_row.day_index)
    old_name = target.get("ref_name")
    # 逻辑外键校验：先按条目所在城市匹配，避免同名景点串到别的城市
    stmt = select(Poi).where(Poi.deleted == 0, Poi.name.contains(name))
    poi = db.scalar(stmt.where(Poi.city == day_plan.get("city"))) if day_plan.get("city") else None
    poi = poi or db.scalar(stmt)
    if poi:
        target.update({
            "ref_id": poi.id,
            "ref_name": poi.name,
            "ticket_price": float(poi.ticket_price or 0),
            "booking_required": poi.booking_required or 0,
            "booking_advance_days": poi.booking_advance_days,
            "degrade_flag": 0,
            "note": None,
        })
        summary = f"把「{old_name}」换成「{poi.name}」（门票 {float(poi.ticket_price or 0):.0f} 元）"
    else:
        target["ref_name"] = name
        summary = f"把「{old_name}」换成「{name}」（景点库未匹配，票价与时长沿用原值）"
    return _save_edit(db, trip, plan, "MANUAL_EDIT", summary)


def delete_item(db: Session, trip: Trip, item_id: int) -> dict:
    """删除当前版本的一个条目并重排序号；不校验删除后当天是否还有内容。"""
    item, day_row = _resolve_item_row(db, trip, item_id)
    plan = copy.deepcopy(current_version(db, trip).content_json)
    day = next(d for d in plan["days"] if d["day_index"] == day_row.day_index)
    target = _locate_item(plan, day_row.day_index, item.seq)
    # 用对象身份过滤，避免同名条目被误删
    day["items"] = [i for i in day["items"] if i is not target]
    _renumber(day)
    return _save_edit(db, trip, plan, "MANUAL_EDIT", f"删除「{target.get('ref_name')}」")


def move_item(db: Session, trip: Trip, item_id: int, direction: str) -> dict:
    """上移/下移一个条目：交换两行的 seq 与时间字段，让展示顺序与时间轴保持一致。

    已是首/末位时直接返回当前行程，不报错也不产生新版本。
    """
    if direction not in ("up", "down"):
        raise ValidationError("direction 只能是 up 或 down")
    item, day_row = _resolve_item_row(db, trip, item_id)
    plan = copy.deepcopy(current_version(db, trip).content_json)
    day = next(d for d in plan["days"] if d["day_index"] == day_row.day_index)
    items = day["items"]
    idx = next((i for i, x in enumerate(items) if x.get("seq") == item.seq), None)
    if idx is None:
        raise NotFoundError("行程条目不存在")
    swap_idx = idx - 1 if direction == "up" else idx + 1
    if swap_idx < 0 or swap_idx >= len(items):
        return serialize_trip(db, trip)
    a, b = items[idx], items[swap_idx]
    # 同时交换时间与时段：只换 seq 会让时间轴与顺序脱节，校验反而报重叠
    a["seq"], b["seq"] = b.get("seq"), a.get("seq")
    for key in ("start_time", "end_time", "duration_min", "period"):
        a[key], b[key] = b.get(key), a.get(key)
    _renumber(day)
    return _save_edit(db, trip, plan, "MANUAL_EDIT", f"调整顺序：{a.get('ref_name')} ↔ {b.get('ref_name')}")


def add_item(db: Session, trip: Trip, payload: dict) -> dict:
    """往指定天追加一个条目；景点类型必须给有效 ref_id，其他类型可只给名称。

    未给时间时默认 10:00 起、时长 90 分钟，随后由重排与校验决定最终位置。
    """
    # 逻辑外键校验——景点条目必须查得到 Poi 才能写入 ref_id
    plan = copy.deepcopy(current_version(db, trip).content_json)
    day = next((d for d in plan["days"] if d["day_index"] == payload["day_index"]), None)
    if not day:
        raise NotFoundError("行程日不存在")
    item_type = payload.get("item_type") or "POI"
    name = payload.get("ref_name")
    price = 0.0
    if item_type == "POI" and payload.get("ref_id"):
        # 景点名称与票价以库为准，忽略前端传入值，防止篡改
        poi = db.scalar(select(Poi).where(Poi.id == payload["ref_id"], Poi.deleted == 0))
        if not poi:
            raise NotFoundError("景点不存在")
        name = poi.name
        price = float(poi.ticket_price or 0)
    if not name:
        raise ValidationError("请提供条目名称或 ref_id")
    start = payload.get("start_time") or "10:00"
    end = payload.get("end_time") or from_minutes(to_minutes(start) + int(payload.get("duration_min") or 90))
    item = {
        "seq": len(day["items"]) + 1,
        "period": payload.get("period") or "AFTERNOON",
        "item_type": item_type,
        "ref_id": payload.get("ref_id"),
        "ref_name": name,
        "start_time": start,
        "end_time": end,
        "duration_min": to_minutes(end) - to_minutes(start),
        "distance_km": 0.0,
        "travel_min": 0,
        "ticket_price": price,
        "booking_required": 0,
        "degrade_flag": 0,
        "note": payload.get("note"),
    }
    day["items"].append(item)
    _renumber(day)
    return _save_edit(db, trip, plan, "MANUAL_EDIT", f"新增「{name}」")


def replace_hotel(db: Session, trip: Trip, lodging_id: int, hotel_id: int) -> dict:
    """替换某一晚的酒店：以库中酒店价格与房型重算该晚总价，并清除该晚降级标记。

    房量不足直接拒绝，因为此时换房等于给用户一个订不到的房间。
    """
    # 逻辑外键校验——酒店必须存在且有房量，不允许写入悬空引用
    lodging = db.scalar(select(TripLodging).where(TripLodging.id == lodging_id, TripLodging.deleted == 0))
    if not lodging:
        raise NotFoundError("住宿安排不存在")
    day = db.scalar(select(TripDay).where(TripDay.id == lodging.trip_day_id))
    hotel = db.scalar(select(Hotel).where(Hotel.id == hotel_id, Hotel.deleted == 0))
    if not day or not hotel:
        raise NotFoundError("酒店不存在")
    if not hotel.available_rooms:
        raise ConflictError("该酒店在查询日期无可订房量")
    plan = copy.deepcopy(current_version(db, trip).content_json)
    day_plan = next((d for d in plan["days"] if d["day_index"] == day.day_index), None)
    if not day_plan or not day_plan.get("lodging"):
        raise NotFoundError("住宿安排不存在")
    rooms = max(1, (plan["trip"]["people_count"] + 1) // 2)
    price = float(hotel.price_min or hotel.price_max or 0)
    day_plan["lodging"].update({
        "hotel_id": hotel.id,
        "hotel_name": hotel.name,
        "room_type": hotel.room_type,
        "price_per_night": price,
        "rooms": rooms,
        "total_price": round(price * rooms, 2),
        "score": float(hotel.score) if hotel.score is not None else None,
        "data_source": hotel.data_source,
        "degrade_flag": 0,
    })
    return _save_edit(db, trip, plan, "MANUAL_EDIT", f"替换住宿为「{hotel.name}」")


def replan(db: Session, trip: Trip) -> dict:
    """智能重排（规则）：保留显式点位，按时段顺延并复核预算，不调用大模型。

    含交通的天整体跳过——交通时刻是外部事实，重排时间会与班次冲突；
    其余天从 9:00 起依次顺延，条目间留 15 分钟缓冲，餐点按 12:00 / 18:00 归位。
    """
    plan = copy.deepcopy(current_version(db, trip).content_json)
    for day in plan.get("days", []):
        if any(i.get("item_type") == "TRANSPORT" for i in day.get("items", [])):
            continue
        cursor = 9 * 60
        for item in sorted(day["items"], key=lambda i: i.get("seq") or 0):
            duration = int(item.get("duration_min") or 90)
            if item.get("period") == "MEAL":
                lunch = item.get("start_time") == "12:00" or item.get("start_time") == "12:00:00"
                start = 12 * 60 if lunch else max(cursor, 18 * 60)
            else:
                start = cursor
            item["start_time"] = from_minutes(start)
            item["end_time"] = from_minutes(start + duration)
            cursor = start + duration + 15
    _recalc_plan(db, trip, plan)
    base = current_version(db, trip)
    save_version(db, trip, plan, "AI_RERANK", "智能重排（规则）：时段顺延、预算复核", base_version_id=base.id)
    return serialize_trip(db, trip)


def build_with_tools(db: Session, user_id: int, conversation_id: int | None,
                     input_: PlanInput, tools: ToolBundle) -> tuple[Trip, dict]:
    """带工具结果的建行程入口：组装风格 → 调引擎 → 落库，并把会话指向新行程。

    供非对话入口（如接口直连）复用同一套编排逻辑，避免与 handle_message 的实现分叉。
    """
    style = get_style(db, input_.style_code)
    plan = build_plan(input_, tools, style)
    trip = create_plan(db, user_id, conversation_id, plan)
    conversation = db.scalar(select(Conversation).where(Conversation.id == conversation_id)) if conversation_id else None
    if conversation:
        conversation.current_trip_id = trip.id
        conversation.last_intent = "NEW_PLAN"
    db.flush()
    return trip, plan
