"""行程接口：行程详情、版本管理、单条目增删改移、换酒店、AI 重排与导出记录。

路由级统一要求 trip:read，真正的写操作再叠加 trip:write；导出另需 export:create。
所有行程都经 get_owned_trip 做归属校验（管理员放行），写操作后记录 profile 行为事件。
"""
import secrets
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.common.auth import get_current_user, get_owned_trip
from app.common.config import settings
from app.common.db import get_db
from app.common.errors import ValidationError
from app.common.pagination import PageParams, paginate
from app.common.ratelimit import enforce
from app.common.rbac import require_permission
from app.export.service import FORMAT_LABEL, download_url, generate_export
from app.itinerary.service import (
    activate_version,
    add_item,
    compare_versions,
    delete_item,
    get_version,
    move_item,
    replace_hotel,
    replan,
    serialize_trip,
    update_item,
)
from app.models import Conversation, Trip, TripDay, TripExport, TripVersion, User
from app.profile.service import record_event
from app.schemas.requests import (
    ExportIn,
    HotelReplaceIn,
    ItemAddIn,
    ItemUpdateIn,
    MoveIn,
    TripUpdateIn,
)

WRITE_PERMISSION = [Depends(require_permission("trip:write"))]

router = APIRouter(prefix="/trips", tags=["trips"], dependencies=[Depends(require_permission("trip:read"))])


@router.get("")
def list_trips(
    keyword: str | None = Query(None, max_length=64),
    status: int | None = Query(None, ge=1, le=4),
    archived: bool | None = Query(None),
    page_params: PageParams = Depends(),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """我的行程列表：只返回本人未删除行程，支持标题/目的地检索、状态与归档过滤。

    列表不展开整棵行程树，只给卡片需要的摘要字段；开始日期与当前版本号
    用两次批量查询补齐，避免逐条查询造成 N+1。
    """
    stmt = select(Trip).where(Trip.user_id == current.id, Trip.deleted == 0)
    if keyword:
        stmt = stmt.where(
            or_(Trip.title.contains(keyword), Trip.dest_cities.contains(keyword))
        )
    if status is not None:
        stmt = stmt.where(Trip.status == status)
    if archived is not None:
        stmt = stmt.where(Trip.archived_flag == (1 if archived else 0))
    page = paginate(
        db,
        stmt,
        page_params,
        allowed_sort={
            "id": Trip.id,
            "updated_at": Trip.updated_at,
            "budget_total": Trip.budget_total,
            "day_count": Trip.day_count,
        },
        default_sort="updated_at:desc",
    )

    trips: list[Trip] = page["items"]
    currents: dict[int, TripVersion] = {}
    start_dates: dict[int, object] = {}
    if trips:
        versions = db.scalars(
            select(TripVersion).where(
                TripVersion.trip_id.in_([t.id for t in trips]),
                TripVersion.current_flag == 1,
                TripVersion.deleted == 0,
            )
        ).all()
        currents = {v.trip_id: v for v in versions}
        version_ids = [v.id for v in currents.values()]
        if version_ids:
            rows = db.execute(
                select(TripDay.trip_version_id, func.min(TripDay.day_date))
                .where(TripDay.trip_version_id.in_(version_ids), TripDay.deleted == 0)
                .group_by(TripDay.trip_version_id)
            ).all()
            start_dates = {version_id: day for version_id, day in rows}

    page["items"] = [
        {
            "id": trip.id,
            "trip_no": trip.trip_no,
            "title": trip.title,
            "origin_city": trip.origin_city,
            "dest_cities": trip.dest_cities,
            "day_count": trip.day_count,
            "night_count": trip.night_count,
            "people_count": trip.people_count,
            "budget_total": float(trip.budget_total) if trip.budget_total is not None else None,
            "budget_level": trip.budget_level,
            "style_code": trip.style_code,
            "status": trip.status,
            "archived_flag": trip.archived_flag,
            "archived_at": trip.archived_at.isoformat() if trip.archived_at else None,
            "degrade_flag": trip.degrade_flag,
            "conversation_id": trip.conversation_id,
            "version_no": currents[trip.id].version_no if trip.id in currents else None,
            "start_date": (
                start_dates.get(currents[trip.id].id) if trip.id in currents else None
            ),
            "updated_at": trip.updated_at.isoformat() if trip.updated_at else None,
        }
        for trip in trips
    ]
    return page


@router.get("/{trip_id}")
def detail(
    trip_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """行程详情：返回当前激活版本的完整结构，先校验归属再序列化。"""
    return serialize_trip(db, get_owned_trip(db, trip_id, current))


@router.patch("/{trip_id}", dependencies=WRITE_PERMISSION)
def update_trip(
    trip_id: int,
    payload: TripUpdateIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """归档/恢复行程：只改 archived_flag，保留 status 的生成/确认/导出状态。"""
    trip = get_owned_trip(db, trip_id, current)
    data = payload.model_dump(exclude_unset=True)
    if data.get("archived") is not None:
        archived = bool(data["archived"])
        trip.archived_flag = 1 if archived else 0
        trip.archived_at = datetime.now() if archived else None
        record_event(
            db, current.id,
            "archive_trip" if archived else "restore_trip",
            "trip", trip.id,
        )
    db.commit()
    return {
        "id": trip.id,
        "status": trip.status,
        "archived_flag": trip.archived_flag,
        "archived_at": trip.archived_at.isoformat() if trip.archived_at else None,
        "updated_at": trip.updated_at.isoformat() if trip.updated_at else None,
    }


@router.delete("/{trip_id}", dependencies=WRITE_PERMISSION)
def delete_trip(
    trip_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """软删行程：同时把仍指向该行程的会话解绑，避免会话详情读取到已删除行程。"""
    trip = get_owned_trip(db, trip_id, current)
    db.execute(
        update(Conversation)
        .where(Conversation.current_trip_id == trip.id)
        .values(current_trip_id=None)
    )
    trip.deleted = 1
    record_event(db, current.id, "delete_trip", "trip", trip.id)
    db.commit()
    return {"id": trip_id, "deleted": True}


@router.post("/{trip_id}/resume", dependencies=WRITE_PERMISSION)
def resume_trip(
    trip_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """为独立行程重新开一条会话，绑定 current_trip_id 后可继续多轮调整。"""
    trip = get_owned_trip(db, trip_id, current)
    if trip.archived_flag == 1:
        raise ValidationError("行程已归档，请先恢复后再继续对话")
    conversation = Conversation(
        user_id=current.id,
        title=trip.title or "我的行程",
        status=1,
        current_trip_id=trip.id,
        message_count=0,
    )
    db.add(conversation)
    db.flush()
    trip.conversation_id = conversation.id
    record_event(db, current.id, "resume_trip", "trip", trip.id)
    db.commit()
    return {
        "conversation_id": conversation.id,
        "trip_id": trip.id,
        "title": conversation.title,
    }


@router.post("/{trip_id}/share", dependencies=WRITE_PERMISSION)
def share_trip(
    trip_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """生成/复用公开分享令牌；已归档行程不允许分享。"""
    trip = get_owned_trip(db, trip_id, current)
    if trip.archived_flag == 1:
        raise ValidationError("行程已归档，请先恢复后再分享")
    if not trip.share_token:
        trip.share_token = secrets.token_urlsafe(18)
    record_event(db, current.id, "share_trip", "trip", trip.id)
    db.commit()
    return {"trip_id": trip.id, "share_token": trip.share_token,
            "share_path": f"/?share={trip.share_token}"}


@router.delete("/{trip_id}/share", dependencies=WRITE_PERMISSION)
def revoke_share(
    trip_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """撤销公开分享：清空令牌后旧链接立即失效。"""
    trip = get_owned_trip(db, trip_id, current)
    trip.share_token = None
    db.commit()
    return {"trip_id": trip.id, "revoked": True}


@router.get("/{trip_id}/versions")
def versions(
    trip_id: int,
    change_type: str | None = Query(None, max_length=32),
    page_params: PageParams = Depends(),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """版本列表：按变更类型过滤，默认按版本号倒序，排序字段受白名单限制。"""
    trip = get_owned_trip(db, trip_id, current)
    stmt = select(TripVersion).where(
        TripVersion.trip_id == trip.id, TripVersion.deleted == 0
    )
    if change_type:
        stmt = stmt.where(TripVersion.change_type == change_type)
    page = paginate(
        db, stmt, page_params,
        allowed_sort={"id": TripVersion.id, "version_no": TripVersion.version_no,
                      "created_at": TripVersion.created_at},
        default_sort="version_no:desc",
    )
    page["items"] = [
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
        for v in page["items"]
    ]
    return page


@router.get("/{trip_id}/versions/compare")
def compare(
    trip_id: int,
    base: int = Query(..., ge=1),
    target: int = Query(..., ge=1),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """对比两个版本：base/target 传版本号，返回条目级差异用于回滚前确认。"""
    return compare_versions(db, get_owned_trip(db, trip_id, current), base, target)


@router.get("/{trip_id}/versions/{version_id}")
def version_detail(
    trip_id: int,
    version_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """查看指定版本的行程快照，不改变当前激活版本。"""
    trip = get_owned_trip(db, trip_id, current)
    return serialize_trip(db, trip, get_version(db, trip, version_id))


@router.post("/{trip_id}/versions/{version_id}/activate", dependencies=WRITE_PERMISSION)
def activate(
    trip_id: int,
    version_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """回滚到指定版本：切换 current_flag 并记一条 rollback_version 行为事件；回滚属写操作，需 trip:write。"""
    result = activate_version(db, get_owned_trip(db, trip_id, current), version_id)
    record_event(db, current.id, "rollback_version", "trip_version", version_id)
    db.commit()
    return result


@router.patch("/{trip_id}/items/{item_id}", dependencies=WRITE_PERMISSION)
def patch_item(
    trip_id: int,
    item_id: int,
    payload: ItemUpdateIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """修改单个行程条目；exclude_none 保证未传字段不被清空，除 trip:read 外还需 trip:write。"""
    result = update_item(
        db, get_owned_trip(db, trip_id, current), item_id, payload.model_dump(exclude_none=True)
    )
    record_event(db, current.id, "adjust_item", "trip", trip_id)
    db.commit()
    return result


@router.delete("/{trip_id}/items/{item_id}", dependencies=WRITE_PERMISSION)
def remove_item(
    trip_id: int,
    item_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """删除行程条目并记录调整事件；删除由服务层生成新版本，不直接改历史。"""
    result = delete_item(db, get_owned_trip(db, trip_id, current), item_id)
    record_event(db, current.id, "adjust_item", "trip", trip_id)
    db.commit()
    return result


@router.post("/{trip_id}/items/{item_id}/move", dependencies=WRITE_PERMISSION)
def move(
    trip_id: int,
    item_id: int,
    payload: MoveIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """在同一天内上移/下移条目，调整顺序后同样会落新版本。"""
    result = move_item(db, get_owned_trip(db, trip_id, current), item_id, payload.direction)
    record_event(db, current.id, "adjust_item", "trip", trip_id)
    db.commit()
    return result


@router.post("/{trip_id}/items", dependencies=WRITE_PERMISSION)
def create_item(
    trip_id: int,
    payload: ItemAddIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """新增行程条目（景点/餐厅/酒店/交通/自由活动），由服务层负责落版本与重算。"""
    result = add_item(db, get_owned_trip(db, trip_id, current), payload.model_dump())
    record_event(db, current.id, "adjust_item", "trip", trip_id)
    db.commit()
    return result


@router.post("/{trip_id}/lodgings/{lodging_id}/replace", dependencies=WRITE_PERMISSION)
def replace(
    trip_id: int,
    lodging_id: int,
    payload: HotelReplaceIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """替换住宿：按 hotel_id 换酒店并同步住宿成本，属于行程调整的一类。"""
    result = replace_hotel(
        db, get_owned_trip(db, trip_id, current), lodging_id, payload.hotel_id
    )
    record_event(db, current.id, "adjust_item", "trip", trip_id)
    db.commit()
    return result


@router.post("/{trip_id}/replan", dependencies=WRITE_PERMISSION)
def ai_replan(
    trip_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """触发智能重排（规则）：按时段顺延与预算复核重排当前行程并写入新版本，需 trip:write。"""
    # 重排会整份重算预算与时段，按用户限流，避免脚本连续触发
    enforce(
        f"gen:{current.id}", settings.gen_rate_limit, settings.gen_rate_window_s,
        "重排过于频繁，请稍后再试",
    )
    result = replan(db, get_owned_trip(db, trip_id, current))
    record_event(db, current.id, "replan", "trip", trip_id)
    db.commit()
    return result


@router.post(
    "/{trip_id}/exports",
    dependencies=[Depends(require_permission("export:create"))],
)
def create_export(
    trip_id: int,
    payload: ExportIn,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """创建导出任务（PDF/长图/公众号文章），除 trip:read 外还需 export:create。"""
    # 导出是 CPU/磁盘密集型操作，单独给更宽的窗口，防止一次性刷满磁盘
    enforce(
        f"export:{current.id}", settings.export_rate_limit, settings.export_rate_window_s,
        "导出过于频繁，请稍后再试",
    )
    trip = get_owned_trip(db, trip_id, current)
    record = generate_export(db, trip, payload.format)
    record_event(db, current.id, "export", "trip", trip.id)
    db.commit()
    return {
        "id": record.id,
        "export_no": record.export_no,
        "format": record.format,
        "file_url": record.file_url,
        # 带签名的短时下载地址：前端可直接打开，不依赖 /static 公开目录
        "download_url": download_url(record.id) if record.status == 2 else None,
        "file_size": record.file_size,
        "page_count": record.page_count,
        "degrade_notice_count": record.degrade_notice_count,
        "status": record.status,
        "fail_reason": record.fail_reason,
    }


@router.get("/{trip_id}/exports")
def exports(
    trip_id: int,
    format: str | None = Query(None, max_length=16),
    status: int | None = Query(None, ge=1, le=3),
    include_expired: bool = Query(False),
    page_params: PageParams = Depends(),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """导出记录列表：默认只返回有效记录（文件仍存在），include_expired=True 时可见已过期项。"""
    trip = get_owned_trip(db, trip_id, current)
    stmt = select(TripExport).where(TripExport.trip_id == trip.id, TripExport.deleted == 0)
    if not include_expired:
        # 默认过滤已过期记录，避免用户点开死链；显式 include_expired=True 时展示全部历史
        stmt = stmt.where(TripExport.expired_flag == 0)
    if format:
        stmt = stmt.where(TripExport.format == format)
    if status:
        stmt = stmt.where(TripExport.status == status)
    page = paginate(
        db, stmt, page_params,
        allowed_sort={"id": TripExport.id, "created_at": TripExport.created_at,
                      "file_size": TripExport.file_size},
        default_sort="id:desc",
    )
    page["items"] = [
        {
            "id": r.id,
            "export_no": r.export_no,
            "format": r.format,
            "format_label": FORMAT_LABEL.get(r.format, r.format),
            "file_url": r.file_url,
            "file_size": r.file_size,
            "page_count": r.page_count,
            "degrade_notice_count": r.degrade_notice_count,
            "status": r.status,
            "fail_reason": r.fail_reason,
            "expired": bool(r.expired_flag),
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in page["items"]
    ]
    return page
