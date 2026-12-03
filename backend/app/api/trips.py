"""行程接口：行程详情、版本管理、单条目增删改移、换酒店、AI 重排与导出记录。

路由级统一要求 trip:read，真正的写操作再叠加 trip:write；导出另需 export:create。
所有行程都经 get_owned_trip 做归属校验（管理员放行），写操作后记录 profile 行为事件。
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.auth import get_current_user, get_owned_trip
from app.common.db import get_db
from app.common.pagination import PageParams, paginate
from app.common.rbac import require_permission
from app.export.service import FORMAT_LABEL, generate_export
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
from app.models import TripExport, TripVersion, User
from app.profile.service import record_event
from app.schemas.requests import ExportIn, HotelReplaceIn, ItemAddIn, ItemUpdateIn, MoveIn

WRITE_PERMISSION = [Depends(require_permission("trip:write"))]

router = APIRouter(prefix="/trips", tags=["trips"], dependencies=[Depends(require_permission("trip:read"))])


@router.get("/{trip_id}")
def detail(
    trip_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """行程详情：返回当前激活版本的完整结构，先校验归属再序列化。"""
    return serialize_trip(db, get_owned_trip(db, trip_id, current))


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
    """触发 AI 重排：基于当前行程与画像重新生成方案，会写入新版本，需 trip:write。"""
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
    trip = get_owned_trip(db, trip_id, current)
    record = generate_export(db, trip, payload.format)
    record_event(db, current.id, "export", "trip", trip.id)
    db.commit()
    return {
        "id": record.id,
        "export_no": record.export_no,
        "format": record.format,
        "file_url": record.file_url,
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
